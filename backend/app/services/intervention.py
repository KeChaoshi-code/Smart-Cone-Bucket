"""r8 parent-task intervention and bounded App manual permission.

No pose or manual odometry is inferred. A permission renews only the right to
issue the next pulse; never an already delivered pulse or an unbounded queue.
"""
from copy import deepcopy
import hashlib
import time
from sqlalchemy import select
from app.models import CooperationPlan, Device, GatewayCommand
from app.services import gateway as g


def report(state):
    value = state.status.get('distance_cooperation')
    return value if isinstance(value, dict) else {}


def supported(state):
    slaves = state.status.get('slaves', [])
    return (state.status.get('manual_intervention_capable') is True and len(slaves) == 1
            and slaves[0].get('intervention_capable') is True)


def require_supported(state, *, manual=False):
    if not supported(state):
        g.fault('manual_control_not_supported' if manual else 'distance_control_not_supported',
                '需同时升级主从桶至 r8 / ESP-NOW v7，并上报两端人工干预能力', 409)


def remaining(lease):
    if not lease or not lease.get('active') or lease.get('server') != g.SERVER_SESSION:
        return 0
    return min(lease['deadline'] - g.utc().timestamp(), lease['monotonic'] - time.monotonic())


def rows(db, plan):
    return list(db.scalars(select(GatewayCommand).where(GatewayCommand.device_id == plan.gateway_id,
        GatewayCommand.action == 'jog', GatewayCommand.status.in_(['queued', 'accepted']))))


def in_flight(db, plan):
    return [r for r in rows(db, plan) if r.payload.get('task_id') == plan.data.get('group_command_id')
            and g.effective_command_status(r) not in g.TERMINAL]


def ready(db, device, state, plan):
    from app.services import cooperation as c
    group = report(state)
    if group.get('command_id') != plan.data.get('group_command_id'):
        g.fault('intervention_task_mismatch', '设备当前父任务与布设任务不一致', 409)
    if group.get('state') != 'paused' or group.get('pause_ready') is not True:
        g.fault('wait_for_group_paused', '请等待整组暂停及两车停车确认', 409)
    raw = [c.target_status(db, device, state, n['target_device_code'], require=True) for n in plan.data['nodes']]
    if group.get('manual_active') or any(r.get('moving') is not False or r.get('manual_active') for r in raw):
        g.fault('another_jog_active', '请先结束当前点动并等待停车回执', 409)
    return raw


def wire_payload(db, device, state, plan, action, values):
    from app.services import cooperation as c
    require_supported(state, manual=action == 'jog')
    parent = db.get(GatewayCommand, plan.data.get('group_command_id'))
    group = report(state)
    if (not parent or parent.boot_id != state.boot_id or group.get('command_id') != parent.id
        or values.get('task_id', parent.id) != parent.id):
        g.fault('intervention_task_mismatch', '人工干预必须引用当前距离协同父任务', 409)
    if state.status.get('_cloud_app_estop_locked'):
        g.fault('estop_locked', '急停锁定中，不能恢复或点动', 409)
    code = values.get('target_device_code') or device.device_code
    if code not in {n['target_device_code'] for n in plan.data['nodes']} or action != 'jog' and code != device.device_code:
        g.fault('intervention_task_mismatch', '整组暂停恢复的目标须为主桶，点动目标须为任务成员', 409)
    for i, node in enumerate(plan.data['nodes']):
        raw = c.target_status(db, device, state, node['target_device_code'], require=True)
        if node['boot_id'] != (state.boot_id if i == 0 else raw.get('boot_id')):
            g.fault('deployment_session_changed', '任务成员已重启，请重新规划', 409)
        if raw.get('quarantined') or raw.get('device_state') == 'local_locked' or (type(raw.get('flags')) is int and raw['flags'] & 128):
            g.fault('target_quarantined', '任务成员已隔离或本地停止锁定', 409)
    if action == 'pause':
        if group.get('state') not in {'preparing', 'leader_running', 'follower_starting', 'both_running'}:
            g.fault('task_control_not_allowed', '当前整组状态不允许暂停', 409)
    elif action == 'resume':
        ready(db, device, state, plan)
        if in_flight(db, plan) or remaining(plan.data.get('_manual')) > 0:
            g.fault('stop_jog_before_resume', '请停止人工会话并等待点动回执后恢复', 409)
        if (group.get('manual_used') or plan.data.get('manual_used')) and values.get('position_confirmed') is not True:
            g.fault('confirm_position_before_resume', '请明确确认两车位置与朝向适合继续剩余路线', 409)
    elif values.get('direction') != 'stop':
        if plan.state!='paused':
            g.fault('wait_for_group_paused','暂停或恢复握手尚未结束，请等待整组暂停确认',409)
        ready(db, device, state, plan)
        if in_flight(db, plan):
            g.fault('command_in_flight', '上一条点动尚未完成，请等待设备回执', 409)
        if values.get('direction') not in {'forward', 'backward', 'left', 'right'} or not 100 <= values.get('duration_ms', 200) <= 500:
            g.fault('invalid_jog', '点动方向无效或脉冲超过100～500ms')
    elif group.get('state') != 'paused':
        g.fault('wait_for_group_paused', '停止点动只用于当前暂停中的父任务', 409)
    result = {**values, 'task_id': parent.id, 'task_revision': parent.payload['task_revision'],
              'target_device_code': code, 'hold': False, 'duration_ms': values.get('duration_ms', 200) if action == 'jog' else 500}
    if code != device.device_code:
        result['target_boot_id'] = c.target_status(db, device, state, code, require=True)['boot_id']
    return result


def issue_jog(db, plan, device, state, code, direction, *, duration=200, pwm=70, lifetime=6):
    from app.services import cooperation as c
    row = g.create_command(db, device, state, plan.user_id, 'jog', {
        'target_device_code': code, 'task_id': plan.data['group_command_id'],
        'direction': direction, 'duration_ms': duration, 'pwm': pwm}, lifetime=lifetime)
    data = deepcopy(plan.data)
    node = next(n for n in data['nodes'] if n['target_device_code'] == code)
    node['command_ids'] = [*node.get('command_ids', []), row.id]
    if direction != 'stop':
        data['manual_used'] = True
        node['pose_uncertain'] = True
    c.persist(plan, data)
    return row


def stop_pulses(db, plan, device, state, code):
    active = in_flight(db, plan)
    stop = next((r for r in active if r.payload.get('direction') == 'stop'), None)
    if stop:
        return stop
    moving = []
    for row in active:
        if row.status == 'queued' and not row.payload.get('_delivered_at'):
            g.receipt(row, 'cancelled', 'manual_permission_closed')
        else:
            moving.append(row.id)
    # A delivered pulse may still move even before the accepted receipt arrives.
    if moving or report(state).get('manual_active'):
        row = issue_jog(db, plan, device, state, code, 'stop')
        row.payload = {**row.payload, '_stops': moving}
        return row
    return None


def audit(db, plan, action, code, **extra):
    from app.services import cooperation as c
    from app.services.audit import record
    value = {'type': action, 'device_code': code, 'at': int(g.utc().timestamp()*1000), **extra}
    data = deepcopy(plan.data)
    data['manual_history'] = [*data.get('manual_history', []), value][-256:]
    c.persist(plan, data)
    record(db, action, 'device', plan.gateway_id, details={'deploymentId': plan.id, **value})


def close(db, plan, device, state, reason='manual_stop'):
    from app.services import cooperation as c
    data = deepcopy(plan.data)
    lease = data.get('_manual', {})
    if not lease.get('active'):
        return
    lease['active'] = False
    sessions = data.get('_manual_sessions', {})
    if lease.get('sid') in sessions:
        sessions[lease['sid']]['closed'] = True
    c.persist(plan, data)
    if g.online(state) and state.server_session == g.SERVER_SESSION and supported(state) and report(state).get('state') == 'paused':
        stop_pulses(db, plan, device, state, lease['code'])
    else:
        for row in rows(db, plan):
            if row.status == 'queued' and not row.payload.get('_delivered_at'):
                g.receipt(row, 'cancelled', reason)
    audit(db, plan, reason, lease['code'])


def tick(db, plan, device, state):
    from app.services import cooperation as c
    lease = plan.data.get('_manual', {})
    if not lease.get('active'):
        return
    if remaining(lease) <= 0 or plan.state != 'paused' or not g.online(state) or state.server_session != g.SERVER_SESSION:
        close(db, plan, device, state, 'manual_timeout')
        return
    if in_flight(db, plan):
        return
    try:
        ready(db, device, state, plan)
    except g.APIError:
        return
    # Leave enough validity for a complete pulse inside the current permission.
    if remaining(lease) >= .25:
        row = issue_jog(db, plan, device, state, lease['code'], lease['direction'], lifetime=remaining(lease))
        row.payload = {**row.payload, '_manual_session': lease['sid']}


def manual(db, plan, device, state, action, value):
    from app.services import cooperation as c
    sid = hashlib.sha256(value.sessionId.encode()).hexdigest()
    data = deepcopy(plan.data)
    sessions = data.setdefault('_manual_sessions', {})
    old = sessions.get(sid)
    lease = data.get('_manual', {})
    if old and old.get('code') != value.device_code:
        g.fault('manual_session_mismatch', '同一手动会话不能切换设备', 409)
    if old and (old.get('closed') or value.seq <= old['seq']):
        return True
    if action == 'stop':
        if len(sessions) >= 512 and sid not in sessions:
            g.fault('too_many_control_sessions', '本任务手动会话过多，请结束任务后重新规划', 409)
        sessions[sid] = {'seq': value.seq, 'closed': True, 'code': value.device_code}
        c.persist(plan, data)
        if lease.get('sid') == sid:
            close(db, plan, device, state)
        return lease.get('sid') != sid
    if plan.state != 'paused':
        g.fault('deployment_not_paused', '请先暂停布设并等待设备确认', 409)
    require_supported(state, manual=True)
    g.require_online(state)
    # Retire an expired permission before considering any new session.
    if lease.get('active') and remaining(lease) <= 0:
        close(db, plan, device, state, 'manual_timeout')
        if lease.get('sid') == sid:
            return True
        data = deepcopy(plan.data); sessions = data.setdefault('_manual_sessions', {}); lease = data.get('_manual', {})
    if lease.get('active') and lease.get('code') != value.device_code:
        g.fault('manual_busy', '另一台设备正在人工调整，请先结束该会话', 409)
    if lease.get('active') and lease.get('sid') != sid:
        close(db, plan, device, state)
        data = deepcopy(plan.data); sessions = data.setdefault('_manual_sessions', {})
    # Renewals are coalesced even while the previous pulse is physically active.
    if not lease.get('active') and not in_flight(db, plan):
        ready(db, device, state, plan)
    if sid not in sessions and len(sessions) >= 512:
        g.fault('too_many_control_sessions', '本任务手动会话过多，请重新规划', 409)
    sessions[sid] = {'seq': value.seq, 'closed': False, 'code': value.device_code}
    first = not lease.get('active') or lease.get('sid') != sid
    data['_manual'] = {'sid': sid, 'code': value.device_code, 'direction': {'fwd':'forward', 'back':'backward'}.get(value.dir, value.dir),
        'active': True, 'deadline': g.utc().timestamp()+.8, 'monotonic': time.monotonic()+.8, 'server': g.SERVER_SESSION}
    c.persist(plan, data)
    if first:
        audit(db, plan, 'manual_move', value.device_code)
    tick(db, plan, device, state)
    return False


def control(db, plan, device, state, action, *, position_confirmed=False):
    from app.services import cooperation as c
    require_supported(state)
    g.require_online(state)
    if action not in {'pause', 'resume'}:
        g.fault('distance_control_not_supported', '距离协同仅支持整组暂停、恢复和中止', 409)
    if action == 'pause' and plan.state in {'paused', 'pause_pending'}:
        close(db, plan, device, state)
        return c.snapshot(plan)
    if plan.state not in ({'running', 'arming','preparing'} if action == 'pause' else {'paused'}) and not (action=='resume' and plan.data.get('startup_suspended')):
        g.fault('task_control_not_allowed', '请等待当前整组操作确认', 409)
    parent=db.get(GatewayCommand,plan.data.get('group_command_id'))
    if action=='pause' and (plan.state=='preparing' or parent and parent.status=='queued' and not parent.payload.get('_delivered_at')):
        data=deepcopy(plan.data);data['startup_suspended']=True
        if parent:parent.payload={**parent.payload,'_suspended':True}
        c.persist(plan,data)
        return c.snapshot(plan)
    if action=='resume' and plan.data.get('startup_suspended'):
        data=deepcopy(plan.data);data.pop('startup_suspended',None)
        if parent:
            from datetime import timedelta
            parent.payload={k:v for k,v in parent.payload.items() if k!='_suspended'}
            parent.expires_at=g.utc()+timedelta(seconds=6)
        c.persist(plan,data)
        return c.snapshot(plan)
    row = g.create_command(db, device, state, plan.user_id, action, {
        'task_id': plan.data.get('group_command_id'), 'target_device_code': device.device_code,
        **({'position_confirmed': position_confirmed} if action == 'resume' else {})})
    data = deepcopy(plan.data)
    data.update(group_control_id=row.id, group_control_action=action, group_control_acked=False, intervention_error='')
    if action == 'pause':
        data['manual_used'] = False
    data['nodes'][0]['command_ids'] = [*data['nodes'][0].get('command_ids', []), row.id]
    plan.state = action + '_pending'
    c.persist(plan, data)
    return c.snapshot(plan)


def consume_event(db, data, event, valid):
    if not valid or event.action not in {'pause', 'resume', 'jog'}:
        return False
    row = db.get(GatewayCommand, event.command_id)
    if row.payload.get('task_id') != data.get('group_command_id'):
        return False
    if row.status in g.TERMINAL and row.status != event.status:
        return True
    if event.command_id == data.get('group_control_id'):
        if event.status == 'completed':
            data['group_control_acked'] = True
        elif event.status in {'rejected', 'stopped'}:
            data['intervention_error'] = event.reason or event.status
    if event.action == 'jog' and event.status in {'rejected', 'stopped'}:
        data['intervention_error'] = event.reason or event.status
        if data.get('_manual'):
            data['_manual']['active'] = False
            sid=data['_manual']['sid']
            if sid in data.get('_manual_sessions', {}): data['_manual_sessions'][sid]['closed']=True
    if event.action == 'jog' and event.status == 'completed' and row.payload.get('direction') == 'stop':
        for identity in row.payload.get('_stops', []):
            previous = db.get(GatewayCommand, identity)
            if previous: g.receipt(previous, 'stopped', 'jog_stopped')
    return True


def queue(db, user, device, state, plan, request):
    """Web /command adapter, using the same serialized pulse gate as App."""
    previous = state.control_clients.get(request.client_id)
    if previous and (previous['user_id'] != user.id or request.request_seq <= previous['seq']):
        g.fault('stale_operator_request', '控制会话归属不匹配或序号已过期', 409)
    if not previous and len(state.control_clients) >= 128:
        g.fault('too_many_control_sessions', '控制会话数量达到上限', 409)
    if request.task_id != plan.data.get('group_command_id'):
        g.fault('intervention_task_mismatch', '请引用当前整组父任务ID', 409)
    if request.action in {'pause', 'resume'}:
        if report(state).get('command_id')!=plan.data.get('group_command_id'):
            g.fault('task_not_started','请等待设备接收父任务；尚未下发的任务请使用布设暂停接口',409)
        if request.target_device_code not in {None, device.device_code}:
            g.fault('intervention_task_mismatch', '整组操作目标必须为主桶', 409)
        control(db, plan, device, state, request.action, position_confirmed=request.position_confirmed is True)
        row = db.get(GatewayCommand, plan.data['group_control_id'])
    else:
        if request.direction == 'stop':
            close(db, plan, device, state)
            active=in_flight(db,plan)
            row=next((r for r in active if r.payload.get('direction')=='stop'),None)
            if row is None:
                # A Web stop uses the actual in-flight target, rather than a
                # changed selector which could leave the moving device alone.
                code=active[0].payload['target_device_code'] if active else request.target_device_code or device.device_code
                row=stop_pulses(db,plan,device,state,code)
                if row is None:row=issue_jog(db,plan,device,state,code,'stop')
        else:
            if remaining(plan.data.get('_manual')) > 0:
                g.fault('manual_busy', 'App手动会话仍有效，请先停止会话', 409)
            row=issue_jog(db,plan,device,state,request.target_device_code or device.device_code,request.direction,
                          duration=request.duration_ms,pwm=request.pwm)
    state.control_clients={**state.control_clients,request.client_id:{'seq':request.request_seq,'user_id':user.id}}
    db.commit()
    return {'device_code':device.device_code,'device_type':device.device_type,'command_id':row.id,'action':row.action,'status':g.effective_command_status(row)}


def watchdog_once():
    """DB locks serialize the timer with App requests and device exchanges."""
    from app.db.session import get_session_factory
    from app.models import User
    from app.services import cooperation as c
    with get_session_factory()() as db:
        identities=list(db.scalars(select(CooperationPlan.id).where(CooperationPlan.state.not_in(c.DONE),
            CooperationPlan.data['_manual']['active'].as_boolean() == True)))
        for identity in identities:
            plan=db.get(CooperationPlan,identity)
            # Same User -> Device order as owned_device; never block the event loop.
            db.scalar(select(User).where(User.id==plan.user_id).with_for_update())
            device=db.scalar(select(Device).where(Device.id==plan.gateway_id).with_for_update())
            db.refresh(plan)
            state=g.gateway_state(db,device)
            tick(db,plan,device,state)
            db.commit()
