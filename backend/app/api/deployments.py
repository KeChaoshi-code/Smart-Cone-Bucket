"""Authenticated App deployments with sequential and distance cooperation."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import hashlib
from typing import Annotated, Any
from fastapi import APIRouter, Depends, Query, Request
from starlette.concurrency import run_in_threadpool
from sqlalchemy import func, select
from app.api.app_gateway import AppUser, body, app_response
from app.api.dependencies import DB
from app.api.gateway import validated
from app.models import CooperationPlan, Device, DeviceBinding, GatewayDevice, GatewayCommand
from app.schemas.api import Input, Code
from app.core.security import verify_password
from app.services.binding_secrets import reveal
from app.services import cooperation as c, gateway as g, app_gateway as a
from app.services import deployment_routes as routes
from pydantic import Field, model_validator
from typing import Literal

router = APIRouter(prefix='/api/v1', tags=['app-deployments'], dependencies=[Depends(app_response)])


def summary(db, master, state, device, raw):
    result = a.device_info(db, device)
    plan = c.active(db, master.id)
    occupied = bool(plan and any(n['target_device_code'] == device.device_code for n in plan.data['nodes']))
    online = bool(g.online(state) and state.server_session == g.SERVER_SESSION and (device.id == master.id or raw.get('online') is True))
    result.update(role={'master_cone': 'master', 'slave_cone': 'slave'}.get(device.device_type),
        setId='set-' + master.device_code, masterCode=None if master.id == device.id else master.device_code,
        set_id='set-' + master.device_code, master_code=None if master.id == device.id else master.device_code,
        bound=result['bound'] if master.id == device.id else True,
        online=online, started=raw.get('armed') is True, occupied=occupied, occupiedByEvent=None,
        activeTaskId=plan.id if occupied else None,
        estopLocked=raw.get('quarantined') is True or state.status.get('_cloud_app_estop_locked') is True,
        available=online and not occupied and result['binding_code'] is not None and raw.get('armed') is False and raw.get('moving') is False
            and not raw.get('quarantined') and not raw.get('snapshot_busy')
            and raw.get('task_state', raw.get('state', raw.get('deployment_state'))) not in {None, 'unknown', 'deploying', 'paused'},
        lastSeenAt=int(state.last_seen_at.timestamp() * 1000) if online else 0)
    distance=master.device_type=='master_cone' and state.status.get('distance_cooperation_capable') is True
    from app.services.intervention import supported
    result['capabilities'] = {**result['capabilities'], 'cooperation': c.capable(master, state), 'distanceCooperation':distance,'deploymentManual':supported(state) and distance}
    result['deploymentLimits'] = {'maxDevices': 2, 'maxSlaves': 1, 'maxSteps': 12, 'routeBudgetMs': 120000,
        'triggerMode': 'leader_path_distance' if distance else 'completion_and_stopped','maxLaunchDistanceM':5 if distance else None,
        'maxTurns':4,'maxTurnPlanEntries':5,'turnDegrees':90,'turnPrecisionM':0.1,'minBudgetForFiveTurnsMs':127100}
    return result


def owned_summaries(db, user):
    masters = db.scalars(select(Device).join(DeviceBinding).where(DeviceBinding.user_id == user.id,
        DeviceBinding.binding_status == 'active', Device.enabled.is_(True)))
    result = []
    for master in masters:
        state = db.get(GatewayDevice, master.id)
        if not state or master.device_type == 'triangle':
            result.append(a.device_info(db, master)); continue
        result.append(summary(db, master, state, master, state.status))
        if not c.capable(master, state):
            continue
        for raw in state.status.get('slaves', []):
            slave = db.scalar(select(Device).where(Device.device_code == raw.get('device_code'),
                Device.device_type == 'slave_cone', Device.enabled.is_(True)))
            if slave:
                result.append(summary(db, master, state, slave, raw))
    return result


@router.get('/device-sets')
def device_sets(master_code: str, user: AppUser, db: DB):
    master = g.owned_device(db, user, master_code)
    state = g.gateway_state(db, master)
    if not c.capable(master, state):
        g.fault('cooperation_not_supported', '三角架或旧版主桶不支持套装协同', 409)
    records = owned_summaries(db, user)
    return {'set_id': 'set-' + master_code, 'setId': 'set-' + master_code, 'master': next(r for r in records if r['device_code'] == master_code),
        'slaves': [{**r, 'order': i + 1} for i, r in enumerate([r for r in records if r.get('masterCode') == master_code])]}


class DeploymentDevice(Input):
    device_code: Code
    device_type: str = Field(min_length=1, max_length=32)
    binding_code: str = Field(strict=True, min_length=1, max_length=128, repr=False)


class Slave(DeploymentDevice):
    order: Annotated[int, Field(strict=True, ge=1, le=1)]


class NewDeployment(Input):
    clientRequestId: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    lane: Annotated[int, Field(strict=True, ge=1, le=8)]
    master: DeploymentDevice
    slaves: list[Slave] = Field(default_factory=list, max_length=1)
    L: float = Field(gt=0, le=10000)
    d: float = Field(gt=0, le=10000)
    note: str = Field(default='', max_length=2000)
    executionMode: Literal['auto','sequential','distance'] = 'auto'
    turns: Any = None
    turn: Any = None

    @model_validator(mode='after')
    def turn_plan(self):
        self.turns = routes.normalize_turns(self.turns, self.turn, self.L)
        self.turn = self.turns[0] if len(self.turns)==1 else None
        return self


class DeploymentAction(Input):
    commandId: str | None = Field(default=None, min_length=1, max_length=128)
    requestId: str | None = Field(default=None, min_length=1, max_length=128)
    skipRequestId: str | None = Field(default=None, min_length=1, max_length=128)
    device_code: Code | None = None
    deviceCode: Code | None = None
    device_type: str | None = Field(default=None, max_length=32)
    confirmed: Annotated[bool, Field(strict=True)] | None = None
    position_confirmed: Annotated[bool, Field(strict=True)] | None = None
    positionConfirmed: Annotated[bool, Field(strict=True)] | None = None
    precheck: dict[str, Annotated[bool, Field(strict=True)]] | None = None
    confirmations: dict[str, Annotated[bool, Field(strict=True)]] | None = None
    reason: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=2000)
    type: str | None = Field(default=None, max_length=32)
    stepSeq: Annotated[int, Field(strict=True, ge=0)] | None = None
    originalCommandId: str | None = Field(default=None, min_length=1, max_length=128)
    reportId: str | None = Field(default=None, min_length=1, max_length=256)
    disposition: str | None = Field(default=None, min_length=1, max_length=64)
    result: str | None = Field(default=None, max_length=16)
    revision: Annotated[int, Field(strict=True, ge=1)] | None = None


class ManualAction(Input):
    commandId: str = Field(min_length=1,max_length=128)
    sessionId: str = Field(min_length=1,max_length=128)
    seq: Annotated[int,Field(strict=True,ge=1,le=4294967295)]
    device_code: Code
    device_type: str = Field(min_length=1,max_length=32)
    dir: str | None = Field(default=None,max_length=16)


def straight(metres):
    return routes.route(metres, [])


def owned_plan(db, user, identity):
    plan = db.get(CooperationPlan, identity)
    if not plan or plan.user_id != user.id:
        g.fault('deployment_not_found', '布设任务不存在', 404)
    device = db.get(Device, plan.gateway_id)
    device = g.owned_device(db, user, device.device_code, lock=True)
    db.refresh(plan)
    return plan, device, g.gateway_state(db, device)


def app_snapshot(db, plan):
    device = db.get(Device, plan.gateway_id)
    state = g.gateway_state(db, device)
    data = plan.data
    distance_mode=data.get('executionMode')=='distance'
    from app.services import intervention as iv
    manual_supported=bool(distance_mode and iv.supported(state))
    lease=data.get('_manual',{})
    group=iv.report(state)
    turns=routes.stored_turns(data)
    may_reveal = db.scalar(select(DeviceBinding.id).where(DeviceBinding.user_id == plan.user_id,
        DeviceBinding.device_id == device.id, DeviceBinding.binding_status == 'active')) is not None
    members = []
    chain_steps = []
    command_ids={identity for n in data['nodes'] for identity in [*n.get('command_ids',[]),*[n.get(k) for k in ('arm_id','prepare_id','task_id','control_id')]] if identity}
    commands={row.id:row for row in db.scalars(select(GatewayCommand).where(GatewayCommand.id.in_(command_ids)))} if command_ids else {}
    for i, node in enumerate(data['nodes']):
        member_device = db.scalar(select(Device).where(Device.device_code == node['target_device_code']))
        try:
            raw = c.target_status(db, device, state, node['target_device_code']) if may_reveal else {}
        except g.APIError:
            raw = {}
        online = bool(may_reveal and g.online(state) and state.server_session == g.SERVER_SESSION and
            (node['target_device_code'] == device.device_code or raw.get('online') is True))
        route = commands.get(node.get('task_id'))
        control_id = node.get('arm_id') or node.get('prepare_id')
        control = commands.get(control_id)
        result = node.get('result')
        progress_raw=data.get('pause_status',{}).get(node['target_device_code'],raw) if distance_mode else raw
        traveled, distance_available, distance_source = distance_progress(node, progress_raw)
        if distance_mode and i==0 and data.get('distance_observed') and type(data.get('leader_travelled_cm')) in (int,float):
            traveled=round(min(node.get('targetM',0),max(0,data['leader_travelled_cm']/100)),4)
            distance_available=True;distance_source='encoder_path_estimate'
        phase = 'skipped_manual' if result == 'skipped_manual' else 'arrived' if result == 'arrived' else raw.get('deployment_state', 'not_started') if node.get('task_id') else 'not_started'
        if plan.state=='paused' and raw.get('deployment_state')=='paused' and raw.get('moving') is False:
            phase='stopped'
        manual_motion=bool(raw.get('manual_active') or distance_mode and group.get('state')=='paused' and raw.get('moving') is True)
        members.append({'device_code': node['target_device_code'], 'role': 'master' if node['target_device_code'] == device.device_code else 'slave',
            'device_type': member_device.device_type if member_device else None,
            'binding_code': reveal(member_device) if member_device and may_reveal and raw else None,
            'name': member_device.name if member_device else node['target_device_code'],
            'order': i, 'online': online, 'targetM': node.get('targetM', 0), 'traveledM': traveled,
            'traveledMAvailable': distance_available, 'traveledMSource': distance_source,
            'poseAvailable':False,'poseMeasured':False,'nextTurnIndex':node.get('nextTurnIndex',int(node.get('turnApplied') is True)),'manualActive':bool(manual_motion or (iv.remaining(lease)>0 and lease.get('code')==node['target_device_code'])),'manualSupported':manual_supported,
            'manualMotionActive':manual_motion,
            'phase': phase, 'startState': phase, 'arrived': result == 'arrived', 'skip': node.get('skip'),
            'verify': node.get('verify', {'state': 'not_done'}), 'revision': data['revision'],
            'stepProgressPercent': raw.get('step_progress_percent'),
            'startCommand': command_snapshot(route or control),
            'report': {'state': 'not_applicable', 'seq': 0, 'sentAt': None, 'ackedAt': None},
            'trigger': ({'type':'leader_path_distance','thresholdM':data['launch_distance_cm']/100,'triggered':data.get('follower_triggered',False)} if distance_mode and i else None),
            'reachedInterval':data.get('follower_triggered',False) if distance_mode and i else None, 'anomaly': data.get('reason') or None})
        if turns:
            pose=routes.schematic_pose({**node,'pose_uncertain':node.get('pose_uncertain',bool(data.get('manual_used')))},progress_raw)
            if pose:
                members[-1].update(pose,poseAvailable=True)
            else:
                members[-1].update(poseSource='unknown_after_manual_intervention' if node.get('pose_uncertain',data.get('manual_used')) else 'device_progress_unavailable')
        ids = list(dict.fromkeys([*node.get('command_ids', []), *[node[k] for k in ('arm_id', 'task_id', 'control_id') if node.get(k)]]))
        for command_id in ids:
            command = commands.get(command_id)
            if command:
                kind = 'start' if command.action == 'deploy' else command.action
                evidence = command_snapshot(command)
                chain_steps.append({'seq': command.seq, 'type': kind, 'from': 'server', 'to': node['target_device_code'],
                    'device_code': node['target_device_code'], 'commandId': command.id, 'cause': kind,
                    'state': evidence['state'], 'at': evidence['sentAt'] or int(command.created_at.timestamp()*1000),
                    'sentAt': evidence['sentAt'], 'ackedAt': evidence['ackedAt'], 'reason': evidence['reason']})
    meta = data.get('metadata', {})
    states = {'preparing': 'starting', 'arming': 'starting', 'pause_pending': 'pausing', 'resume_pending': 'resuming', 'retry_pending': 'retrying'}
    result = ('completed_with_exception' if any(n.get('result') == 'skipped_manual' for n in data['nodes']) else 'completed') if plan.state == 'completed' else None
    return {'deploymentId': plan.id, 'eventId': None, 'name': meta.get('name', ''), 'lane': meta.get('lane'),
        'state': states.get(plan.state, plan.state), 'result': result, 'executionMode': data.get('executionMode','sequential'),
        'capabilities':{'pause':not distance_mode or manual_supported,'resume':not distance_mode or manual_supported,'manual':manual_supported,'pose':False,'poseEstimate':bool(turns),'multiTurn':True},
        'pauseReady':group.get('pause_ready') is True if distance_mode else plan.state=='paused',
        'manualActive':bool(group.get('manual_active') or iv.remaining(lease)>0),
        'resumeRequiresPositionConfirmation':bool(group.get('manual_used') or data.get('manual_used')),
        'interventionError':data.get('intervention_error') or None,
        'manualUnavailableReason':None if manual_supported else '请同时升级主从桶至r8并上报人工干预能力；位姿暂不可用',
        'distanceCooperation':{'state':data.get('distance_state','idle'),'launchDistanceM':data['launch_distance_cm']/100,'leaderTraveledM':data.get('leader_travelled_cm',0)/100,
            'followerTriggered':data.get('follower_triggered',False),'distanceSource':'encoder_path_estimate'} if distance_mode else None,
        'params': {'L': meta.get('L'), 'd': meta.get('d'), 'N': max(0, len(members) - 1), 'unit': 'm', 'turns':turns,'turn':turns[0] if len(turns)==1 else None},
        'devices': members, 'revision': data['revision'], 'chain': {'mode': 'leader_path_distance' if distance_mode else 'completion_and_stopped', 'steps': sorted(chain_steps + data.get('turn_history',[]) + [{**entry,'seq':0,'from':'app','to':entry['device_code'],'state':'recorded'} for entry in data.get('manual_history',[])], key=lambda s:s.get('at') or 0),
            'nextExpected': {'type': 'completion', 'device_code': members[data['index']]['device_code'], 'deviceCode': members[data['index']]['device_code']} if data['index'] < len(members) else None},
        'master_code': device.device_code, 'hasSkip': any(n.get('result') == 'skipped_manual' for n in data['nodes']),
        'L': meta.get('L'), 'd': meta.get('d'), 'N': max(0, len(members) - 1),
        'anomalies': [data['reason']] if data.get('reason') else [],
        **{k: data.get(k) for k in ('createdAt', 'startedAt', 'updatedAt', 'completedAt')},
        'warnings': (['r8人工点动冻结自动路线进度；实测位姿未知，恢复前须明确确认位置朝向'] if manual_supported else ['r7仅支持整组停止后重新规划，人工干预须同时升级主从桶至r8']) if distance_mode else
            ['顺序接力：前一台路线完成并确认停车后启动下一台；d仅用于目标距离计算，不是实测间距或触发阈值'],
        'poseEstimateNotice':'pos/headingDeg为路线进度示意估算，非实测；起始方向假设为北，人工调整后必须重新确认' if turns else None}


def command_snapshot(row):
    if row is None:
        return {'state': 'not_sent', 'commandId': None, 'sentAt': None, 'ackedAt': None, 'reason': None}
    accepted = next((r for r in row.receipts if r['status'] in {'accepted', 'completed'}), None)
    stamp = row.payload.get('_delivered_at')
    return {'state': 'acked' if row.status in {'accepted', 'completed'} else g.effective_command_status(row),
        'deviceStatus': g.effective_command_status(row), 'commandId': row.id,
        'sentAt': int(datetime.fromisoformat(stamp).timestamp()*1000) if stamp else None,
        'ackedAt': int(datetime.fromisoformat(accepted['at']).timestamp()*1000) if accepted else None,
        'reason': row.receipts[-1].get('reason') or None if row.receipts else None}


def distance_progress(node, raw):
    return routes.distance_progress(node,raw)


@router.post('/deployments', status_code=201)
async def create_deployment(request: Request, user: AppUser, db: DB):
    raw=await body(request)
    if isinstance(raw.get('slaves'),list) and len(raw['slaves'])>1:
        g.fault('deployment_capacity_exceeded','当前r8设备协议仅支持一主一从，请减少从桶或先升级设备协议',409)
    value = validated(NewDeployment, raw)
    return await run_in_threadpool(create_deployment_record, db, user, value)


def create_deployment_record(db, user, value):
    if value.L < len(value.slaves) * value.d:
        g.fault('invalid_params', 'L必须不小于从桶数乘以d')
    device = g.owned_device(db, user, value.master.device_code, lock=True)
    validate_device_credentials(device, value.master, 'master_cone')
    state = g.gateway_state(db, device)
    for s in value.slaves:
        if s.device_type != 'slave_cone':
            g.fault('invalid_device_type', '从桶device_type必须为slave_cone')
        c.target_status(db, device, state, s.device_code, require=False)
        slave = g.device_by_code(db, s.device_code, lock=True)
        validate_device_credentials(slave, s, 'slave_cone')
    nodes = [{'target_device_code': device.device_code, 'steps': routes.route(value.L,value.turns), 'pwm': 70, 'planned_spacing_cm': 0, 'targetM': value.L}]
    for s in value.slaves:
        distance = float(Decimal(str(value.L)) - Decimal(str(value.d)) * s.order)
        nodes.append({'target_device_code': s.device_code, 'steps': routes.route(distance,value.turns), 'pwm': 70,
            'planned_spacing_cm': 0, 'targetM': distance})
    mode=value.executionMode
    if mode=='auto':
        previous=db.scalar(select(CooperationPlan).where(CooperationPlan.user_id==user.id,CooperationPlan.request_id==value.clientRequestId))
        mode=previous.data.get('executionMode','sequential') if previous else 'distance' if value.slaves and state.status.get('distance_cooperation_capable') is True else 'sequential'
    launch=None
    if mode=='distance':
        centimetres=Decimal(str(value.d))*100
        if centimetres!=centimetres.to_integral_value() or not 1<=centimetres<=500:
            g.fault('invalid_launch_distance','距离协同的d为主车先行距离，须为0.01～5米且精确到厘米')
        launch=int(centimetres)
    metadata=value.model_dump(exclude={'clientRequestId','master','slaves','executionMode'})
    plan = c.create(db, user, device, value.clientRequestId, nodes,metadata=metadata,
        execution_mode=mode,launch_distance_cm=launch)
    db.commit()
    return app_snapshot(db, plan)


def validate_device_credentials(device, supplied, expected_type):
    if supplied.device_type != expected_type or device.device_type != expected_type:
        g.fault('invalid_device_type', '设备类型与对应主从角色不一致')
    if not device.binding_code_hash:
        g.fault('binding_code_not_configured', '设备尚未配置绑定码，请管理员逐台设置')
    if not verify_password(supplied.binding_code, device.binding_code_hash):
        g.fault('invalid_binding_code', '设备绑定码不正确')
    if not device.binding_code_ciphertext:
        from app.services.binding_secrets import remember
        remember(device, supplied.binding_code)


@router.get('/deployments')
def list_deployments(user: AppUser, db: DB, state: str | None = None,
                     page: Annotated[int, Query(ge=1)] = 1, size: Annotated[int, Query(ge=1, le=200)] = 20):
    query = select(CooperationPlan).where(CooperationPlan.user_id == user.id)
    if state == 'active':
        query = query.where(CooperationPlan.state.not_in(c.DONE))
    elif state:
        query = query.where(CooperationPlan.state == state)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(CooperationPlan.created_at.desc()).offset((page-1)*size).limit(size))
    return {'items': [app_snapshot(db, p) for p in rows], 'page': page, 'size': size, 'total': total}


@router.get('/deployments/{identity}')
@router.get('/deployments/{identity}/record')
def deployment(identity: str, user: AppUser, db: DB):
    plan, _, _ = owned_plan(db, user, identity)
    return app_snapshot(db, plan)


@router.delete('/deployments/{identity}', status_code=204)
def cancel_deployment(identity: str, user: AppUser, db: DB):
    plan, _, _ = owned_plan(db, user, identity)
    if plan.state != 'ready':
        g.fault('deployment_not_ready', '仅待启动任务可以取消', 409)
    plan.state = 'cancelled'; db.commit()


@router.post('/deployments/{identity}/{action}')
async def deployment_action(identity: str, action: str, request: Request, user: AppUser, db: DB):
    if action not in {'start', 'pause', 'resume', 'abort', 'retry', 'skip', 'verify', 'complete'}:
        g.fault('unknown_action', '操作不存在', 404)
    value = validated(DeploymentAction, await body(request)).model_dump(exclude_none=True)
    return await run_in_threadpool(app_action, db, user, identity, action, value)


def app_action(db, user, identity, action, value):
    plan, device, state = owned_plan(db, user, identity)
    value = dict(value)
    if action in {'retry', 'skip', 'verify'}:
        from app.schemas.gateway import resolve_device_code
        try:
            code = resolve_device_code({'device_code': value.get('device_code'), 'deviceId': value.get('deviceCode')})
        except ValueError:
            g.fault('bad_request', '需要有效且一致的device_code')
        member = next((n for n in plan.data['nodes'] if n['target_device_code'] == code), None)
        if member is None:
            g.fault('task_identity_mismatch', '设备不属于当前布设任务', 409)
        expected_type = 'master_cone' if code == device.device_code else 'slave_cone'
        if value.get('device_type', expected_type) != expected_type:
            g.fault('invalid_device_type', '操作设备类别与任务成员不一致')
        value.pop('deviceCode', None)
        value.update(device_code=code, device_type=expected_type)
    key = value.get('commandId') or value.get('requestId') or value.get('skipRequestId')
    if action not in {'verify','pause'} and (not isinstance(key, str) or not 1 <= len(key) <= 128):
        g.fault('bad_request', '操作需要有效幂等请求编号')
    digest = hashlib.sha256(g.compact({'action': action, 'value': value})).hexdigest()
    actions = plan.data.get('actions', {})
    if key in actions:
        if actions[key]['digest'] != digest:
            g.fault('idempotency_conflict', '同一请求编号内容不一致', 409)
        from fastapi.responses import JSONResponse
        if action=='pause':
            from app.services.intervention import close
            close(db,plan,device,state)
            cached=app_snapshot(db,plan)
            db.commit()
        else:cached = deepcopy(actions[key]['response'])
        for member in cached.get('devices', []):
            registered = db.scalar(select(Device).where(Device.device_code == member['device_code']))
            member['binding_code'] = reveal(registered) if registered else None
        return JSONResponse(status_code=200 if action == 'complete' else 202, content=cached, headers={'Cache-Control': 'no-store'})
    if action == 'start':
        if value.get('confirmed') is not True or not isinstance(value.get('precheck'), dict) or not all(value['precheck'].get(k) is True for k in ('startLineConfirmed', 'orderConfirmed', 'safetyConfirmed')):
            g.fault('precheck_required', '启动前须确认起点、设备顺序与现场安全')
        c.start(db, plan, device, state)
    elif action == 'verify':
        if plan.state != 'pending_verify' or type(value.get('revision')) is not int or value.get('revision') != plan.data['revision']:
            g.fault('stale_revision', '请在动作结束后读取最新revision再核验', 409)
        data = deepcopy(plan.data)
        node = next((n for n in data['nodes'] if n['target_device_code'] == value.get('device_code')), None)
        if not node or value.get('result') not in {'pass', 'fail'}:
            g.fault('invalid_params', '核验设备或结果无效')
        node['verify'] = {'state': value['result'], 'note': str(value.get('note', ''))[:2000], 'verifiedAt': int(g.utc().timestamp()*1000)}
        c.persist(plan, data)
    elif action == 'complete':
        if plan.state != 'pending_verify' or any(n.get('verify', {}).get('state') != 'pass' for n in plan.data['nodes']):
            g.fault('not_all_verified', '需完成全部设备或跳过处置核验', 409)
        data = deepcopy(plan.data); data['completedAt'] = int(g.utc().timestamp()*1000)
        plan.state = 'completed'; c.persist(plan, data)
    elif action=='pause' and plan.state in c.DONE|{'ready','paused','pending_verify','blocked'}:
        from app.services.intervention import close
        close(db,plan,device,state)
    elif action=='pause' and plan.state in {'preparing','arming'} and plan.data.get('executionMode')!='distance':
        g.require_online(state)
        data=deepcopy(plan.data);data['startup_suspended']=True
        g.cancel_active(db,device,'startup_pause',exclude_lighting=True)
        node=data['nodes'][data['index']]
        row=c.issue(db,device,state,plan,node,'disarm')
        data['startup_stop_id']=row.id
        c.persist(plan,data)
    elif action=='resume' and plan.data.get('startup_suspended') and plan.data.get('executionMode')!='distance':
        if value.get('confirmed') is not True:g.fault('confirmation_required','恢复前须确认现场安全')
        g.require_online(state)
        row=db.get(GatewayCommand,plan.data['startup_stop_id'])
        raw=c.target_status(db,device,state,plan.data['nodes'][plan.data['index']]['target_device_code'],require=True)
        if row.status!='completed' or raw.get('armed') is not False or raw.get('moving') is not False:
            g.fault('stop_confirmation_pending','请等待启动准备已停止的设备回执',409)
        data=deepcopy(plan.data);data.pop('startup_suspended',None)
        node=data['nodes'][data['index']];node['arm_acked']=False
        c.begin_node(db,device,state,plan,node,raw);c.persist(plan,data)
    else:
        if action == 'resume' and value.get('confirmed') is not True:
            g.fault('confirmation_required', '恢复前须确认现场安全')
        if action in {'retry', 'skip'}:
            node = plan.data['nodes'][min(plan.data['index'], len(plan.data['nodes'])-1)]
            if value.get('device_code') != node['target_device_code']:
                g.fault('task_identity_mismatch', '操作目标不是当前阻断设备', 409)
            if action == 'retry' and value.get('type') == 'report':
                g.fault('report_retry_not_supported', '本版按完成停车接力，不支持间距报告重试', 409)
            if action == 'retry' and (value.get('type') != 'start_command' or value.get('originalCommandId') not in {node.get('task_id'), node.get('control_id'), node.get('arm_id')}):
                g.fault('task_identity_mismatch', '重试需引用当前步骤的原指令；固件使用新操作ID与新版本重试剩余动作', 409)
            if action == 'skip':
                confirmations = value.get('confirmations', {})
                if not isinstance(confirmations, dict) or not value.get('reason') or not value.get('disposition') or not all(confirmations.get(k) is True for k in ('deviceStoppedOrRemoved', 'nextPathSafe', 'understandException')):
                    g.fault('skip_confirmation_required', '跳过需要处置方式和三项现场安全确认')
                plan.data = {**plan.data, 'skipEvidence': value}
        if 'position_confirmed' in value and 'positionConfirmed' in value and value['position_confirmed']!=value['positionConfirmed']:
            g.fault('bad_request','位置确认字段不一致')
        c.control(db, plan, device, state, 'stop' if action == 'abort' else action,
            position_confirmed=value.get('position_confirmed',value.get('positionConfirmed',False)))
    result = app_snapshot(db, plan)
    if action == 'start':
        result['commandId'] = plan.data.get('group_command_id') or plan.data['nodes'][0].get('arm_id')
    if action == 'verify':
        result['verify'] = node['verify']
    if key:
        cached = deepcopy(result)
        for member in cached.get('devices', []):
            member.pop('binding_code', None)
        plan.data = {**plan.data, 'actions': {**plan.data.get('actions', {}), key: {'digest': digest, 'response': cached}}}
    db.commit()
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=200 if action in {'verify', 'complete'} else 202, content=result, headers={'Cache-Control': 'no-store'})


@router.post('/deployments/{identity}/manual/{action}',status_code=202)
async def manual_action(identity:str,action:str,request:Request,user:AppUser,db:DB):
    if action not in {'move','stop'}:g.fault('unknown_action','操作不存在',404)
    raw=await body(request)
    if action=='move' and raw.get('dir') not in {'fwd','back','left','right'}:
        g.fault('invalid_direction','方向须为fwd/back/left/right')
    value=validated(ManualAction,raw)
    return await run_in_threadpool(manual_record,db,user,identity,action,value)


def manual_record(db,user,identity,action,value):
    plan,device,state=owned_plan(db,user,identity)
    node=next((n for n in plan.data['nodes'] if n['target_device_code']==value.device_code),None)
    if not node:g.fault('not_found','设备不属于当前布设任务',404)
    expected='master_cone' if value.device_code==device.device_code else 'slave_cone'
    if value.device_type!=expected:g.fault('invalid_device_type','设备类别与任务记录不一致')
    from app.services.intervention import manual
    ignored=manual(db,plan,device,state,action,value)
    # Keep the 300ms keepalive path independent of the growing command history.
    from app.services import intervention as iv
    raw=c.target_status(db,device,state,value.device_code)
    traveled=distance_progress(node,plan.data.get('pause_status',{}).get(value.device_code,raw))[0]
    if value.device_code==device.device_code and plan.data.get('distance_observed'):
        traveled=round(min(node.get('targetM',0),max(0,plan.data.get('leader_travelled_cm',0)/100)),4)
    lease=plan.data.get('_manual',{})
    motion=bool(raw.get('manual_active') or iv.report(state).get('state')=='paused' and raw.get('moving') is True)
    active=bool(motion or iv.remaining(lease)>0 and lease.get('code')==value.device_code)
    result={'deploymentId':plan.id,'state':{'pause_pending':'pausing','resume_pending':'resuming'}.get(plan.state,plan.state),
        'device_code':value.device_code,'traveledM':traveled,'targetM':node.get('targetM',0),
        'phase':'stopped' if plan.state=='paused' else raw.get('deployment_state','not_started'),
        'poseAvailable':False,'manualActive':active,
        'manualSupported':plan.data.get('executionMode')=='distance' and iv.supported(state),
        'manualMotionActive':motion,'ignored':ignored}
    db.commit()
    return result
