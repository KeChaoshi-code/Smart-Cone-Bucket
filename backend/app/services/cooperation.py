"""Gateway-mediated, receipt-driven coordination. No timing-based motion inference."""
from copy import deepcopy
import hashlib
from uuid import uuid4
from sqlalchemy import select
from app.models import CooperationPlan, Device, GatewayCommand, GatewayDevice, ConeOperationDevice
from app.services import gateway as g

DONE = {'completed', 'aborted', 'cancelled'}
TASK_ACTIONS = {'pause', 'resume', 'retry', 'skip', 'rejoin'}
WIRE_KEYS = {'pwm', 'duration_ms', 'steps', 'hold', 'target_device_code', 'target_boot_id',
             'task_revision', 'task_phase', 'planned_spacing_cm', 'task_id',
             'launch_distance_cm', 'slave_task_id', 'slave_boot_id', 'slave_task_revision', 'slave_steps', 'slave_pwm',
             'direction','position_confirmed'}


def capable(device, state):
    return device.device_type == 'master_cone' and state.status.get('cooperation_capable') is True


def target_status(db, device, state, code=None, *, require=False):
    code = code or device.device_code
    if code == device.device_code:
        return state.status
    if not capable(device, state):
        g.fault('cooperation_not_supported', '只有支持协同协议的主锥桶可以转发从桶指令')
    entries = state.status.get('slaves', [])
    raw = next((s for s in entries if s.get('device_code') == code), None)
    registered = db.scalar(select(Device).where(Device.device_code == code))
    if not raw or not registered or not registered.enabled or registered.device_type != 'slave_cone' or raw.get('device_type') != 'slave_cone':
        g.fault('unknown_slave', '目标不是该主锥桶上报的已登记从锥桶', 403)
    if require and (raw.get('online') is not True or not isinstance(raw.get('boot_id'), str) or len(raw['boot_id']) != 8):
        g.fault('slave_offline', '从锥桶离线或尚未上报启动编号', 409)
    return {**raw, 'deployment_id': raw.get('task_id', ''), 'deployment_state': raw.get('task_state', raw.get('state', 'unknown')),
            'deployment_step': raw.get('step', 0), 'deployment_total': raw.get('total', 0)}


def payload(db, device, state, action, values):
    """Bind every new-protocol command to the current gateway and target epochs."""
    values = {**values}
    if action == 'distance_deploy':
        from app.services.distance_cooperation import wire_payload
        return wire_payload(db,device,state,values)
    if action in {'pause','resume','jog'}:
        plan=active(db,device.id)
        if plan and plan.data.get('executionMode')=='distance':
            from app.services.intervention import wire_payload
            return wire_payload(db,device,state,plan,action,values)
        if action=='jog':
            g.fault('intervention_task_mismatch','点动仅用于已确认暂停的距离协同父任务',409)
    code = values.get('target_device_code') or device.device_code
    if code != device.device_code or action in TASK_ACTIONS:
        if not capable(device, state):
            g.fault('cooperation_not_supported', '设备类型或固件不支持主从任务控制', 409)
    if not capable(device, state):
        return values
    raw = target_status(db, device, state, code, require=True)
    if state.status.get('_cloud_app_estop_locked') and action in {'deploy', 'retry', 'resume'}:
        g.fault('estop_locked', '网关急停锁定中，请先启用主桶解锁', 409)
    if code != device.device_code and (action in g.MOTION or action in {'reset_encoders', 'snapshot'} or values.get('hold')):
        g.fault('slave_action_not_supported', '从锥桶只支持启停、路线和任务控制', 409)
    if raw.get('quarantined') and action in {'arm', 'deploy', 'resume', 'retry'}:
        g.fault('target_quarantined', '设备已隔离，请先停车并解除隔离', 409)
    values['target_device_code'] = code
    if code != device.device_code:
        values['target_boot_id'] = raw['boot_id']
    revision = raw.get('task_revision', 0)
    if type(revision) is not int or not 0 <= revision <= 4294967295:
        g.fault('invalid_task_revision', '设备路线版本无效', 409)
    if action in {'deploy', 'retry', 'skip', 'rejoin'}:
        # Reserved versions also survive status lag; never reuse a queued version.
        versions = state.status.get('_cloud_target_revisions', {})
        revision = max(revision, versions.get(code, 0)) + 1
        state.status = {**state.status, '_cloud_target_revisions': {**versions, code: revision}}
    if revision > 4294967295:
        g.fault('task_revision_exhausted', '路线版本已耗尽，需要重新配置设备', 409)
    values['task_revision'] = revision
    if action in TASK_ACTIONS:
        if values.get('task_id') != raw.get('deployment_id') or not values.get('task_id'):
            g.fault('task_identity_mismatch', '任务编号与目标当前路线不一致', 409)
        phase = raw.get('deployment_state')
        allowed = {'pause': {'deploying'}, 'resume': {'paused'}, 'retry': {'failed'},
                   'skip': {'failed', 'paused', 'deploying'}, 'rejoin': {'skipped', 'idle', 'cancelled'}}
        if phase not in allowed[action] or (action == 'rejoin' and (raw.get('moving') or raw.get('armed'))):
            g.fault('task_control_not_allowed', '当前路线状态不允许此操作', 409)
        if action in {'pause', 'resume'} and raw.get('task_paused') is None and state.status.get('pause_capable') is not True:
            g.fault('pause_not_supported', '固件未上报暂停续跑能力', 409)
    if action == 'deploy':
        values.setdefault('task_phase', 'deployment')
        values.setdefault('planned_spacing_cm', 0)
    return values


def active(db, gateway_id):
    return db.scalar(select(CooperationPlan).where(CooperationPlan.gateway_id == gateway_id,
        CooperationPlan.state.not_in(DONE)).order_by(CooperationPlan.created_at.desc()).limit(1))


def latest(db, gateway_id):
    return db.scalar(select(CooperationPlan).where(CooperationPlan.gateway_id == gateway_id)
        .order_by(CooperationPlan.created_at.desc()).limit(1))


def persist(plan, data):
    if data == plan.data:
        return
    data['revision'] = data.get('revision', 0) + 1
    data['updatedAt'] = int(g.utc().timestamp() * 1000)
    plan.data = deepcopy(data)


def stop_plan(db, device, state, reason):
    plan = active(db, device.id)
    if not plan:
        return
    data = deepcopy(plan.data)
    plan.state = 'aborted'
    data.update(reason=reason, state='aborted')
    if data.get('_manual'):data['_manual']['active']=False
    for session in data.get('_manual_sessions',{}).values():session['closed']=True
    persist(plan, data)


def cancel(db, plan, device, state, reason='operator_stopped'):
    """Release scheduling even if a physical stop cannot currently be delivered."""
    g.cancel_active(db, device, 'cooperation_stopped', exclude_lighting=True)
    g.cancel_future_plans(db, device.id)
    state.hold = None
    data = deepcopy(plan.data)
    plan.state = 'aborted'
    data.update(state='aborted', reason=reason, cancelledAt=int(g.utc().timestamp() * 1000))
    if data.get('executionMode') == 'distance':
        data['distance_state'] = 'aborted'
    if data.get('_manual'):
        data['_manual']['active'] = False
    for session in data.get('_manual_sessions', {}).values():
        session['closed'] = True
    # The distance protocol stops the whole group through the master. Sequential
    # execution stops its current target; an unreachable slave must not keep the
    # cloud reservation alive or prevent a stop request to the gateway itself.
    node = data['nodes'][min(data['index'], len(data['nodes']) - 1)]
    target = device.device_code if data.get('executionMode') == 'distance' else node['target_device_code']
    delivery = dict(status='unavailable', command_id=None, target_device_code=target, unavailable_targets=[])
    try:
        g.require_online(state)
    except g.APIError as error:
        delivery['unavailable_targets'].append(dict(device_code=target, reason=error.code))
    else:
        for candidate in dict.fromkeys([target, device.device_code]):
            try:
                row = g.create_command(db, device, state, plan.user_id, 'disarm',
                    dict(pwm=70, duration_ms=500, target_device_code=candidate))
            except g.APIError as error:
                delivery['unavailable_targets'].append(dict(device_code=candidate, reason=error.code))
                continue
            delivery.update(status='partial' if delivery['unavailable_targets'] else 'queued',
                            command_id=row.id, target_device_code=candidate)
            break
    data['stop_request'] = delivery
    persist(plan, data)
    g.record(db, 'cooperation_cancelled', 'device', device.id,
             details={'deployment_id': plan.id, 'reason': reason, 'stop_request': delivery})
    return snapshot(plan)


def events(db, device, state, batch, base):
    """Consume only contiguous events. ACK and plan mutations share exchange commit."""
    window = state.status.get('_cloud_events')
    if not window or window.get('boot') != state.boot_id:
        window = {'boot': state.boot_id, 'ack': base}
    ack = window['ack']
    plan = active(db, device.id)
    data = deepcopy(plan.data) if plan else None
    distance_mode = bool(data and data.get('executionMode') == 'distance')
    for event in sorted(batch, key=lambda e: e.event_seq):
        if event.event_seq <= ack:
            continue
        if event.event_seq != ack + 1:
            break
        row = db.get(GatewayCommand, event.command_id)
        expected_target = row.payload.get('target_device_code', device.device_code) if row else None
        valid = bool(row and row.device_id == device.id and row.boot_id == state.boot_id
            and row.action == event.action and expected_target == event.target_device_code
            and row.payload.get('task_revision', 0) == event.task_revision)
        # A retried route retains its deploy ID but has a new version.
        node = data['nodes'][data['index']] if data and data['index'] < len(data['nodes']) else None
        route_event = bool(not distance_mode and node and node.get('task_id') == event.command_id and event.action == 'deploy'
            and node['target_device_code'] == event.target_device_code and node.get('task_revision') == event.task_revision)
        if valid:
            g.receipt(row, event.status, event.reason)
            if (row.action == 'arm' and row.id == state.status.get('_cloud_app_unlock_command')
                and event.target_device_code == device.device_code and event.status in {'accepted', 'completed'}
                and state.status.get('armed') is True and state.status.get('device_state') != 'local_locked'):
                state.status = {**state.status, '_cloud_app_estop_locked': False, '_cloud_app_unlock_command': None}
        if distance_mode:
            from app.services.distance_cooperation import consume_event
            route_event = consume_event(db,device,state,data,event,valid)
        if not distance_mode and node and (valid or route_event) and plan.state not in DONE:
            if event.command_id == node.get('prepare_id'):
                if event.status == 'completed':
                    node['prepare_acked'] = True
                elif event.status in {'rejected', 'stopped'}:
                    plan.state = 'blocked'; data['reason'] = event.reason or event.status
            if event.command_id == node.get('arm_id') and event.status == 'completed':
                node['arm_acked'] = True
            if route_event:
                if event.status == 'completed':
                    node['motion_complete'] = True
                elif event.status in {'rejected', 'stopped'}:
                    plan.state = 'blocked'; data['reason'] = event.reason or event.status
            if event.command_id == node.get('control_id'):
                if event.status == 'completed':
                    node['control_acked'] = True
                elif event.status in {'rejected', 'stopped'}:
                    plan.state = 'blocked'; data['reason'] = event.reason or event.status
        # Obsolete/unknown events are recorded as ignored, then consumed so the
        # finite device replay buffer cannot deadlock on an abandoned plan.
        from app.services.audit import record
        record(db, 'device_replay_event' if valid or route_event else 'device_event_ignored', 'device', device.id,
               details={'event_seq': event.event_seq, 'command_id': event.command_id,
                        'target_device_code': event.target_device_code, 'task_revision': event.task_revision})
        ack = event.event_seq
    state.status = {**state.status, '_cloud_events': {'boot': state.boot_id, 'ack': ack}}
    if plan:
        persist(plan, data)
    return ack


def occupied_elsewhere(db, device_ids):
    return db.scalar(select(ConeOperationDevice.id).where(ConeOperationDevice.device_id.in_(device_ids),
        ConeOperationDevice.operation_status.in_(['created', 'grouping', 'ready', 'active', 'returning', 'paused'])).limit(1))


def create(db, user, device, request_id, nodes, phase='deployment', metadata=None, *, auto_prepare=False, execution_mode='sequential', launch_distance_cm=None):
    metadata = metadata or {}
    identity_metadata={**metadata}
    if not identity_metadata.get('turns'):identity_metadata.pop('turns',None)
    if identity_metadata.get('turn') is None:identity_metadata.pop('turn',None)
    identity = {'nodes': nodes, 'phase': phase, 'metadata': identity_metadata}
    if auto_prepare:
        identity['auto_prepare'] = True
    if execution_mode != 'sequential':
        identity.update(execution_mode=execution_mode,launch_distance_cm=launch_distance_cm)
    fingerprint = hashlib.sha256(g.compact(identity)).hexdigest()
    previous = db.scalar(select(CooperationPlan).where(CooperationPlan.user_id == user.id, CooperationPlan.request_id == request_id))
    if previous:
        if previous.fingerprint != fingerprint:
            g.fault('idempotency_conflict', '同一请求编号的内容不一致', 409)
        return previous
    state = g.gateway_state(db, device)
    g.require_online(state)
    if state.status.get('_cloud_app_estop_locked'):
        g.fault('estop_locked', '网关急停锁定中，请先明确启用主桶解锁，再启动接力', 409)
    if not capable(device, state) or state.status.get('event_replay_capable') is not True:
        g.fault('cooperation_not_supported', '需使用支持协同及事件补传的新固件主锥桶', 409)
    from app.services.distance_cooperation import device_active
    if device_active(state):
        g.fault('distance_cooperation_in_progress','设备尚未确认整组距离协同已停止，请等待停止回执',409)
    if execution_mode == 'distance':
        from app.services.distance_cooperation import validate
        validate(db,device,state,nodes,launch_distance_cm)
    elif execution_mode != 'sequential':
        g.fault('invalid_params','未知协同执行模式')
    existing = active(db, device.id)
    if existing:
        g.fault('active_deployment_exists', '该主锥桶已有未结束的布设任务', 409, detail={'deploymentId': existing.id})
    if state.hold or any(r.status == 'queued' and r.expires_at > g.utc() and r.action != 'light_test' for r in g.command_rows(db, device.id, active=True)):
        g.fault('device_occupied', '已有控制指令待确认，请等待设备处理后再创建接力', 409)
    codes = [n['target_device_code'] for n in nodes]
    if len(set(codes)) != len(codes) or not 1 <= len(nodes) <= 2:
        g.fault('invalid_params', '当前固件支持最多两台不同设备', 400)
    for node in nodes:
        raw = target_status(db, device, state, node['target_device_code'], require=True)
        if (type(raw.get('armed')) is not bool or (raw.get('armed') is not False and not auto_prepare)
            or raw.get('moving') is not False or raw.get('quarantined') or raw.get('snapshot_busy')
            or raw.get('deployment_state') in {None, 'unknown', 'deploying', 'paused'}):
            g.fault('device_occupied', '创建接力需要目标在线、停车、无运行路线且未隔离；网页会自动完成启停准备', 409)
    ids = list(db.scalars(select(Device.id).where(Device.device_code.in_(codes))))
    # Lock shared members across gateways, so a slave cannot be reserved twice.
    list(db.scalars(select(Device).where(Device.id.in_(ids)).order_by(Device.id).with_for_update()))
    for other in db.scalars(select(CooperationPlan).where(CooperationPlan.state.not_in(DONE))):
        if set(codes) & {n['target_device_code'] for n in other.data['nodes']}:
            g.fault('device_occupied', '设备已被其他布设任务占用', 409)
    if occupied_elsewhere(db, ids):
        g.fault('device_occupied', '设备已被既有锥桶作业占用', 409)
    now = int(g.utc().timestamp() * 1000)
    plan = CooperationPlan(id='dep-' + uuid4().hex, user_id=user.id, gateway_id=device.id,
        request_id=request_id, fingerprint=fingerprint, state='ready', data={
            'task_phase': phase, 'index': 0, 'reason': '', 'revision': 1, 'gateway_boot': state.boot_id,
            'server_session': g.SERVER_SESSION, 'createdAt': now, 'updatedAt': now, 'startedAt': None,
            'completedAt': None, 'executionMode': execution_mode, 'launch_distance_cm':launch_distance_cm, 'metadata': metadata,
            'auto_prepare': auto_prepare,
            'nodes': [{**n, 'result': None, 'verify': {'state': 'not_done'}, 'boot_id': target_status(db, device, state, n['target_device_code']).get('boot_id', state.boot_id)} for n in nodes], 'actions': {}})
    db.add(plan); db.flush()
    return plan


def issue(db, device, state, plan, node, action):
    values = {'pwm': node.get('pwm', 70), 'duration_ms': 500, 'target_device_code': node['target_device_code']}
    if action == 'deploy':
        values.update(steps=node['steps'], task_phase=plan.data['task_phase'], planned_spacing_cm=node.get('planned_spacing_cm', 0))
    elif action in TASK_ACTIONS:
        values['task_id'] = node['task_id']
    row = g.create_command(db, device, state, plan.user_id, action, values)
    node['command_ids'] = [*node.get('command_ids', []), row.id]
    return row


def begin_node(db, device, state, plan, node, raw):
    """Web prepares an already-enabled, stationary target before normal arm/deploy.

    Keep the firmware's disarmed start contract; require the disarm receipt and
    actual parked state instead of asking the operator to toggle each device.
    """
    if raw.get('moving') is not False or raw.get('quarantined') or raw.get('snapshot_busy') or raw.get('deployment_state') in {None, 'unknown', 'deploying', 'paused'}:
        g.fault('device_occupied', '目标仍在运动、执行路线或未准备就绪', 409)
    if raw.get('armed') is True and plan.data.get('auto_prepare'):
        node['prepare_id'] = issue(db, device, state, plan, node, 'disarm').id
        plan.state = 'preparing'
    elif raw.get('armed') is False:
        node['arm_id'] = issue(db, device, state, plan, node, 'arm').id
        plan.state = 'arming'
    else:
        g.fault('device_occupied', '启动前目标须停车、禁用且未隔离', 409)


def start(db, plan, device, state):
    if plan.state != 'ready':
        g.fault('deployment_not_ready', '仅待启动布设可以启动', 409)
    g.require_online(state)
    if state.status.get('_cloud_app_estop_locked'):
        g.fault('estop_locked', '网关急停锁定中，请先明确启用主桶解锁，再启动接力', 409)
    if plan.data['gateway_boot'] != state.boot_id or plan.data['server_session'] != g.SERVER_SESSION:
        g.fault('deployment_session_changed', '设备或服务器会话已变化，请重新创建计划', 409)
    if plan.data.get('executionMode') == 'distance':
        from app.services.distance_cooperation import start as distance_start
        return distance_start(db,plan,device,state)
    data = deepcopy(plan.data)
    data.update(startedAt=int(g.utc().timestamp() * 1000), reason='')
    node = data['nodes'][0]
    raw = target_status(db, device, state, node['target_device_code'], require=True)
    begin_node(db, device, state, plan, node, raw)
    persist(plan, data)


def advance(db, device, state):
    plan = active(db, device.id)
    if not plan or plan.state == 'ready':
        return
    data = deepcopy(plan.data)
    if data['gateway_boot'] != state.boot_id or data['server_session'] != g.SERVER_SESSION:
        stop_plan(db, device, state, 'gateway_or_server_restarted'); return
    if data.get('executionMode') == 'distance':
        from app.services.distance_cooperation import advance as distance_advance
        return distance_advance(db,plan,device,state)
    if data.get('startup_suspended'):
        return
    if data['index'] >= len(data['nodes']):
        return
    node = data['nodes'][data['index']]
    try:
        raw = target_status(db, device, state, node['target_device_code'], require=True)
    except g.APIError:
        plan.state = 'blocked'; data['reason'] = 'target_offline'
        persist(plan, data); return
    if node.get('boot_id') != (state.boot_id if node['target_device_code'] == device.device_code else raw.get('boot_id')):
        stop_plan(db, device, state, 'target_restarted'); return
    for key in ('prepare_id', 'arm_id', 'control_id', 'task_id'):
        row = db.get(GatewayCommand, node[key]) if node.get(key) else None
        if row and g.effective_command_status(row) in {'expired', 'rejected', 'cancelled'} and plan.state not in {'blocked', 'paused'}:
            # A retried task uses a new control ID; its old failure is expected.
            if key == 'task_id' and (node.get('retried') or node.get('control_action') == 'skip'):
                continue
            plan.state = 'blocked'; data['reason'] = 'command_' + g.effective_command_status(row)
    if plan.state == 'preparing' and node.get('prepare_acked') and raw.get('armed') is False and raw.get('moving') is False:
        node['arm_id'] = issue(db, device, state, plan, node, 'arm').id
        plan.state = 'arming'
    elif plan.state == 'arming' and node.get('arm_acked') and raw.get('armed') is True and raw.get('moving') is False:
        row = issue(db, device, state, plan, node, 'deploy')
        node.update(task_id=row.id, task_revision=row.payload['task_revision'], result='running')
        plan.state = 'running'
    elif plan.state in {'pause_pending', 'resume_pending', 'retry_pending', 'skip_pending'} and node.get('control_acked'):
        action = node['control_action']
        phase = raw.get('deployment_state')
        matching = raw.get('deployment_id') == node.get('task_id') and raw.get('task_revision') == node.get('task_revision')
        if matching and action == 'pause' and phase == 'paused' and raw.get('moving') is False:
            plan.state = 'paused'
        elif matching and action in {'resume', 'retry'} and phase in {'deploying', 'deployed'}:
            plan.state = 'running'
        elif matching and action == 'skip' and phase == 'skipped' and raw.get('moving') is False and raw.get('armed') is False and raw.get('quarantined') is True:
            node['result'] = 'skipped_manual'; node['skip'] = data.get('skipEvidence', {})
            node['motion_complete'] = False
            data['index'] += 1; plan.state = 'next'
    if plan.state == 'running' and node.get('motion_complete') and raw.get('deployment_state') == 'deployed' and raw.get('deployment_id') == node.get('task_id') and raw.get('task_revision') == node.get('task_revision') and raw.get('moving') is False and raw.get('armed') is False:
        node['result'] = 'arrived'; data['index'] += 1; plan.state = 'next'
    if plan.state == 'next':
        if data['index'] == len(data['nodes']):
            plan.state = 'pending_verify'
        else:
            following = data['nodes'][data['index']]
            try:
                next_raw = target_status(db, device, state, following['target_device_code'], require=True)
                if following.get('boot_id') != next_raw.get('boot_id', state.boot_id):
                    g.fault('target_not_ready')
                begin_node(db, device, state, plan, following, next_raw)
            except g.APIError:
                plan.state = 'blocked'; data['reason'] = 'next_target_not_ready'
    from app.services.deployment_routes import observe_turns
    observe_turns(data,[raw if n is node else {} for n in data['nodes']],timestamp=int(g.utc().timestamp()*1000))
    persist(plan, data)


def control(db, plan, device, state, action, *, confirmed=False, accept_skipped=False, position_confirmed=False):
    if action == 'stop' and plan.state not in DONE:
        return cancel(db, plan, device, state)
    data = deepcopy(plan.data)
    if data.get('executionMode') == 'distance' and action not in {'stop','verify'}:
        from app.services.intervention import control as group_control
        return group_control(db,plan,device,state,action,position_confirmed=position_confirmed)
    if action == 'verify':
        if plan.state != 'pending_verify' or not confirmed or (any(n['result'] == 'skipped_manual' for n in data['nodes']) and not accept_skipped):
            g.fault('verification_required', '动作完成后须人工核验，并明确接受跳过结果', 409)
        for node in data['nodes']:
            node['verify'] = {'state': 'pass', 'verifiedAt': int(g.utc().timestamp() * 1000)}
        plan.state = 'completed'; data['completedAt'] = int(g.utc().timestamp() * 1000)
    else:
        if plan.state in DONE or plan.state in {'ready', 'pending_verify'} and action != 'stop':
            g.fault('task_control_not_allowed', '当前接力状态不允许此操作', 409)
        node = data['nodes'][min(data['index'], len(data['nodes']) - 1)]
        g.require_online(state)
        if not node.get('task_id'):
            g.fault('task_not_started', '当前目标尚无可控制的路线；请中止并重新规划，不能重试或跳过未知任务', 409)
        if action == 'skip' and (plan.state != 'blocked' or node['target_device_code'] == device.device_code):
            g.fault('skip_not_allowed', '仅允许跳过异常阻断的从锥桶', 409)
        allowed = {'pause': {'running'}, 'resume': {'paused'}, 'retry': {'blocked'}, 'skip': {'blocked'}}
        if plan.state not in allowed.get(action, set()):
            g.fault('task_control_not_allowed', '请等待当前操作确认后再控制', 409)
        # Suppress obsolete queued controls; never resurrect the old deploy.
        for pending in g.command_rows(db, device.id, active=True):
            if pending.status == 'queued' and pending.action != 'light_test':
                g.receipt(pending, 'cancelled', 'task_control_superseded')
        row = issue(db, device, state, plan, node, action)
        node.update(control_id=row.id, control_action=action, control_acked=False, motion_complete=False)
        node['task_revision'] = row.payload['task_revision']
        if action == 'retry':
            node['retried'] = True
        plan.state = action + '_pending'
    persist(plan, data)
    return snapshot(plan)


def snapshot(plan):
    if not plan:
        return {'state': 'idle', 'nodes': [], 'index': 0, 'task_id': None, 'reason': ''}
    data = deepcopy(plan.data)
    index = data['index']
    phase = data['task_phase']
    public_state = {'pending_verify': f'awaiting_{phase}_verification', 'completed': f'{phase}_verified'}.get(plan.state, plan.state)
    return {**{k: v for k, v in data.items() if k not in {'server_session', 'gateway_boot', 'actions', '_manual', '_manual_sessions', 'pause_status'}},
            'deploymentId': plan.id, 'state': public_state,
            'task_id': data['nodes'][index].get('task_id') if index < len(data['nodes']) else None}
