"""Firmware distance trigger, r8 intervention, and receipt-driven route tracking."""
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select
from app.models import CooperationPlan, GatewayCommand
from app.services import gateway as g

WIRE_KEYS = {'launch_distance_cm', 'slave_task_id', 'slave_boot_id', 'slave_task_revision', 'slave_steps', 'slave_pwm'}
ACTIVE_STATES = {'preparing', 'leader_running', 'follower_starting', 'both_running', 'pausing', 'paused', 'resuming'}


def is_distance(plan):
    return bool(plan and plan.data.get('executionMode') == 'distance')


def device_active(state):
    report=state.status.get('distance_cooperation')
    return isinstance(report,dict) and report.get('state') in ACTIVE_STATES


def validate(db, device, state, nodes, launch):
    from app.services import cooperation as c
    if device.device_type != 'master_cone' or state.status.get('distance_cooperation_capable') is not True:
        g.fault('distance_cooperation_not_supported', '主桶固件尚未支持distance_deploy，请升级r7或使用顺序接力', 409)
    if len(nodes) != 2 or nodes[0]['target_device_code'] != device.device_code or nodes[1]['target_device_code'] == device.device_code:
        g.fault('invalid_params', '距离协同必须依次包含当前主桶和其上报的一只从桶')
    if type(launch) is not int or not 1 <= launch <= 500:
        g.fault('invalid_launch_distance', '主车先行距离须为1～500整数厘米')
    path = sum(s['value'] for s in nodes[0]['steps'] if s['action'] in {'forward', 'backward'})
    if launch > path:
        g.fault('invalid_launch_distance', '主车先行距离不能超过主车路线的前进/后退总路径长度')
    c.target_status(db, device, state, nodes[1]['target_device_code'], require=True)
    if device_active(state):
        g.fault('distance_cooperation_in_progress', '设备仍在执行或停止距离协同，请等待整组停车确认', 409)


def wire_payload(db, device, state, values):
    """Called internally, with both routes; server owns all IDs and revisions."""
    from app.services import cooperation as c
    slave_code = values.pop('_slave_code')
    nodes = [{'target_device_code':device.device_code,'steps':values['steps']},
             {'target_device_code':slave_code,'steps':values['slave_steps']}]
    validate(db, device, state, nodes, values['launch_distance_cm'])
    if state.status.get('_cloud_app_estop_locked'):
        g.fault('estop_locked', '急停锁定中，请先明确启用解锁', 409)
    versions = dict(state.status.get('_cloud_target_revisions', {}))
    revisions = []
    for code in (device.device_code, slave_code):
        raw = c.target_status(db, device, state, code, require=True)
        if raw.get('armed') is not False or raw.get('moving') is not False or raw.get('quarantined') or raw.get('snapshot_busy') or raw.get('device_state') == 'local_locked' or raw.get('deployment_state') in {None, 'unknown', 'deploying', 'paused'}:
            g.fault('deployment_not_ready', '距离协同下发前两车须在线、停车禁用且无活动路线', 409)
        current = raw.get('task_revision', 0)
        if type(current) is not int or type(versions.get(code, 0)) is not int:
            g.fault('invalid_task_revision', '设备路线版本无效', 409)
        revision = max(current, versions.get(code, 0)) + 1
        if not 1 <= revision <= 4294967295:
            g.fault('task_revision_exhausted', '路线版本已耗尽，请重新配置设备', 409)
        versions[code] = revision; revisions.append(revision)
    state.status = {**state.status, '_cloud_target_revisions':versions}
    slave = c.target_status(db, device, state, slave_code, require=True)
    return {**values, 'target_device_code':device.device_code, 'task_revision':revisions[0],
            'slave_task_revision':revisions[1], 'slave_boot_id':slave['boot_id'], 'hold':False, 'duration_ms':500}


def prepare_or_dispatch(db, plan, device, state, data):
    from app.services import cooperation as c
    for index, node in enumerate(data['nodes']):
        raw = c.target_status(db, device, state, node['target_device_code'], require=True)
        if node['boot_id'] != (state.boot_id if index == 0 else raw.get('boot_id')):
            g.fault('deployment_session_changed', '目标已重启，请重新创建计划', 409)
        if raw.get('moving') is not False or raw.get('quarantined') or raw.get('snapshot_busy') or raw.get('deployment_state') in {None, 'unknown', 'deploying', 'paused'}:
            g.fault('deployment_not_ready', '两车须停车、无活动路线且未隔离', 409)
        if raw.get('armed') is True:
            if not data.get('auto_prepare'):
                g.fault('deployment_not_ready', '距离协同由主桶自动启用两车，请先禁用控制', 409)
            node['prepare_id'] = c.issue(db, device, state, plan, node, 'disarm').id
            node['prepare_acked'] = False
            data['preparing_target'] = index; plan.state = 'preparing'
            return
        if raw.get('armed') is not False:
            g.fault('deployment_not_ready', '目标控制状态未知', 409)
    master, slave = data['nodes']
    parent_id, slave_id = uuid4().hex, uuid4().hex
    row = g.create_command(db, device, state, plan.user_id, 'distance_deploy', {
        'pwm':master.get('pwm',70), 'steps':master['steps'], 'task_phase':data['task_phase'],
        'launch_distance_cm':data['launch_distance_cm'], 'slave_steps':slave['steps'],
        'slave_pwm':slave.get('pwm',70), 'slave_task_id':slave_id, '_slave_code':slave['target_device_code'],
    }, command_id=parent_id)
    # This is a traceable embedded route, never a second HTTP motion command.
    child = GatewayCommand(id=slave_id, device_id=device.id, user_id=plan.user_id, boot_id=state.boot_id,
        seq=row.seq, action='deploy', status='queued', receipts=[], created_at=g.utc(),
        expires_at=g.utc()+timedelta(seconds=250), payload={
            '_embedded_parent':row.id, 'target_device_code':slave['target_device_code'],
            'target_boot_id':row.payload['slave_boot_id'], 'task_revision':row.payload['slave_task_revision'],
            'steps':slave['steps'], 'pwm':slave.get('pwm',70), 'duration_ms':500,'task_phase':data['task_phase']})
    db.add(child); db.flush()
    master.update(task_id=row.id, task_revision=row.payload['task_revision'],result='waiting',command_ids=[*master.get('command_ids',[]),row.id])
    slave.update(task_id=child.id, task_revision=child.payload['task_revision'],result='waiting',command_ids=[*slave.get('command_ids',[]),child.id])
    data.update(group_command_id=row.id, distance_state='queued', index=0)
    data.pop('preparing_target',None)
    plan.state='arming'


def start(db, plan, device, state):
    from app.services import cooperation as c
    data=deepcopy(plan.data)
    validate(db,device,state,data['nodes'],data['launch_distance_cm'])
    data.update(startedAt=int(g.utc().timestamp()*1000),reason='')
    prepare_or_dispatch(db,plan,device,state,data)
    c.persist(plan,data)


def consume_event(db, device, state, data, event, valid):
    from app.services.intervention import consume_event as intervention_event
    if intervention_event(db,data,event,valid):return True
    if not valid and event.action != 'deploy':
        return False
    for node in data['nodes']:
        if event.target_device_code != node['target_device_code']:
            continue
        if valid and event.command_id == node.get('prepare_id'):
            if event.status=='completed':node['prepare_acked']=True
            elif event.status in {'rejected','stopped'}:data['failure']=event.reason or event.status
            return True
        if event.command_id==node.get('task_id') and event.task_revision==node.get('task_revision'):
            if event.action=='deploy':
                if event.status=='completed':node['motion_complete']=True
                elif event.status in {'rejected','stopped'}:data['failure']=event.reason or event.status
                elif event.status=='accepted':node['result']='running'
                return True
            if valid and event.action=='distance_deploy' and node['target_device_code']==device.device_code:
                if event.status=='completed':data['group_complete']=True
                elif event.status in {'rejected','stopped'}:data['failure']=event.reason or event.status
                return True
    return False


def abort(db, plan, device, state, data, reason, *, stop=True):
    from app.services import cooperation as c
    g.cancel_active(db,device,reason,exclude_lighting=True)
    if stop and not data.get('stop_command_id'):
        row=g.create_command(db,device,state,plan.user_id,'disarm',{'pwm':70,'duration_ms':500,'target_device_code':device.device_code})
        data['stop_command_id']=row.id
    if data.get('_manual'):data['_manual']['active']=False
    for session in data.get('_manual_sessions',{}).values():session['closed']=True
    plan.state='aborted';data['reason']=reason;data['distance_state']='aborted'
    c.persist(plan,data)


def advance(db, plan, device, state):
    from app.services import cooperation as c
    data=deepcopy(plan.data)
    if plan.state=='pending_verify':return
    try:
        raw=[c.target_status(db,device,state,n['target_device_code'],require=True) for n in data['nodes']]
    except g.APIError:
        abort(db,plan,device,state,data,'target_offline');return
    if any(n['boot_id']!=(state.boot_id if i==0 else raw[i].get('boot_id')) for i,n in enumerate(data['nodes'])):
        abort(db,plan,device,state,data,'target_restarted');return
    if data.get('startup_suspended'):return
    if plan.state=='preparing':
        node=data['nodes'][data['preparing_target']]
        row=db.get(GatewayCommand,node['prepare_id'])
        if data.get('failure') or g.effective_command_status(row) in {'expired','rejected','cancelled','stopped'}:
            abort(db,plan,device,state,data,data.get('failure') or 'preparation_failed');return
        status=raw[data['preparing_target']]
        if node.get('prepare_acked') and status.get('armed') is False and status.get('moving') is False:
            try:prepare_or_dispatch(db,plan,device,state,data)
            except g.APIError as error:
                abort(db,plan,device,state,data,error.code);return
        c.persist(plan,data);return
    parent=db.get(GatewayCommand,data.get('group_command_id'))
    if parent is None:return
    if data.get('failure') or g.effective_command_status(parent) in {'expired','rejected','cancelled','stopped'}:
        abort(db,plan,device,state,data,data.get('failure') or 'command_'+g.effective_command_status(parent));return
    report=state.status.get('distance_cooperation')
    matching=isinstance(report,dict) and report.get('command_id')==parent.id and report.get('slave_task_id')==data['nodes'][1]['task_id']
    if not matching:
        if data.get('distance_observed'):abort(db,plan,device,state,data,'group_identity_changed')
        return
    data['distance_observed']=True
    phase=report.get('state')
    if phase=='aborted':
        abort(db,plan,device,state,data,str(report.get('reason') or 'device_aborted')[:256]);return
    if phase not in ACTIVE_STATES|{'completed'}:return
    data['distance_state']=phase
    data['follower_triggered']=report.get('follower_triggered') is True
    travelled=report.get('leader_travelled_cm')
    if type(travelled) in (int,float) and 0<=travelled<=1000000:
        data['leader_travelled_cm']=travelled
    for i,node in enumerate(data['nodes']):
        status=raw[i]
        task_matches=status.get('deployment_id')==node['task_id'] and status.get('task_revision')==node['task_revision']
        if task_matches:
            if status.get('deployment_state') in {'failed','cancelled','skipped'}:
                abort(db,plan,device,state,data,'member_route_failed');return
            if status.get('moving') is True and phase not in {'pausing','paused','resuming'}:node['result']='running'
            if node.get('motion_complete') and status.get('deployment_state')=='deployed' and status.get('moving') is False and status.get('armed') is False:
                node['result']='arrived'
    data['pause_ready']=report.get('pause_ready') is True
    data['manual_active']=report.get('manual_active') is True
    control=db.get(GatewayCommand,data['group_control_id']) if data.get('group_control_id') else None
    if control and g.effective_command_status(control) in {'expired','rejected','stopped','cancelled'}:
        data['intervention_error']=data.get('intervention_error') or 'control_'+g.effective_command_status(control)
    if phase=='paused':
        plan.state='paused' if report.get('pause_ready') is True else 'pause_pending'
        if data.get('group_control_action')=='pause' and control and control.status in {'queued','accepted'} and not data.get('group_control_acked'):
            plan.state='pause_pending'
        if data.get('group_control_action')=='resume' and control and control.status not in {'expired','rejected','stopped','cancelled'}:
            plan.state='resume_pending'
    elif phase=='pausing':plan.state='pause_pending'
    elif phase=='resuming':plan.state='resume_pending'
    elif control and control.status not in {'expired','rejected','stopped','cancelled'} and (data.get('group_control_action')=='pause' or not data.get('group_control_acked')):
        plan.state=data.get('group_control_action','pause')+'_pending'
    elif phase=='preparing':plan.state='arming'
    else:plan.state='running'
    # Paused is established from the device report, never just an HTTP202.
    if phase=='paused' and not data.get('pause_status'):
        data['pause_status']={n['target_device_code']:deepcopy(r) for n,r in zip(data['nodes'],raw)}
    if phase not in {'paused','pausing','resuming'} and plan.state=='running':
        data.pop('pause_status',None)
        if data.get('group_control_action')=='resume' and data.get('group_control_acked'):
            data['manual_used']=False
            if control and control.payload.get('position_confirmed') is True:
                for node in data['nodes']:node['pose_uncertain']=False
    data['index']=1 if data['nodes'][0].get('result')=='arrived' else 0
    stopped=all(r.get('deployment_id')==n['task_id'] and r.get('task_revision')==n['task_revision'] and
        r.get('deployment_state')=='deployed' and r.get('moving') is False and r.get('armed') is False for r,n in zip(raw,data['nodes']))
    if phase=='completed' and data.get('group_complete') and stopped:
        for node in data['nodes']:
            node['result']='arrived'
            g.receipt(db.get(GatewayCommand,node['task_id']),'completed','parent_confirmed_both_routes_complete')
        plan.state='pending_verify';data['index']=len(data['nodes'])
    from app.services.deployment_routes import observe_turns
    observe_turns(data,raw,timestamp=int(g.utc().timestamp()*1000))
    c.persist(plan,data)
    from app.services.intervention import tick
    tick(db,plan,device,state)


def queue(db,user,device,state,request):
    from app.services import cooperation as c
    slaves=state.status.get('slaves',[])
    if len(slaves)!=1:g.fault('unknown_slave','距离协同需要一只已上报的从桶',409)
    if request.target_device_code and request.target_device_code!=device.device_code:
        g.fault('invalid_params','distance_deploy的目标必须是当前网关主桶')
    previous=state.control_clients.get(request.client_id)
    if previous and previous['user_id']!=user.id:g.fault('control_session_owner_mismatch','控制会话归属不匹配',403)
    key='distance:'+request.client_id+':'+str(request.request_seq)
    if previous and request.request_seq<=previous['seq'] and not db.scalar(select(CooperationPlan.id).where(CooperationPlan.user_id==user.id,CooperationPlan.request_id==key)):
        g.fault('stale_operator_request','控制端请求序号已过期')
    if not previous and len(state.control_clients)>=128:g.fault('too_many_control_sessions','控制会话数量已达上限')
    nodes=[{'target_device_code':device.device_code,'pwm':request.pwm,'steps':[s.model_dump() for s in request.steps]},
           {'target_device_code':slaves[0]['device_code'],'pwm':request.slave_pwm or request.pwm,'steps':[s.model_dump() for s in request.slave_steps]}]
    plan=c.create(db,user,device,key,nodes,request.task_phase or 'deployment',execution_mode='distance',launch_distance_cm=request.launch_distance_cm)
    if plan.state=='ready':c.start(db,plan,device,state)
    state.control_clients={**state.control_clients,request.client_id:{'seq':max(request.request_seq,(previous or {}).get('seq',0)),'user_id':user.id}}
    db.commit()
    row=db.get(GatewayCommand,plan.data['group_command_id'])
    return {'device_code':device.device_code,'device_type':device.device_type,'command_id':row.id,'action':row.action,
            'status':g.effective_command_status(row),'deploymentId':plan.id,'executionMode':'distance'}
