"""Transactional alarms. Caller locks the device before any alarm mutation."""
from datetime import datetime,timedelta,timezone
import hashlib
import json
import secrets
from sqlalchemy import event,select
from sqlalchemy.orm import Session
from app.core.errors import APIError
from app.models import Alarm,ConeOperation,ConeOperationDevice,Device,DeviceStatus,OperationLog,TriangleTask
from app.services.alarm_rules import Observation,TITLES,fresh,observations,policy
from app.services.audit import record,safe
from app.services.cone_rules import ACTIVE as CONE_ACTIVE
from app.services.triangle_rules import ACTIVE as TRIANGLE_ACTIVE

PUBLIC_FIELDS=['id','alarm_code','alarm_type','severity','device_id','event_id','cone_operation_id','triangle_task_id',
               'status','revision','title','description','details','observed_at','created_at','updated_at',
               'acknowledged_at','resolved_at','closed_at']
SERVER_ONLY={'device_offline','master_cone_offline','slave_cone_offline','low_battery','follow_distance_abnormal'}


def public_alarm(row):
    return {name:safe(getattr(row,name)) for name in PUBLIC_FIELDS}


def aggregate(evidence):
    values=[entry['active'] for entry in evidence.values()]
    if any(value is True for value in values): return True
    if not values or any(value is None for value in values): return None
    return False


def queue(db,row,kind='alarm_updated'):
    from app.schemas.history import AlarmResponse
    db.flush()
    messages=db.info.setdefault('alarm_notifications',{})
    if row.id in messages and messages[row.id][0]=='alarm_created': kind='alarm_created'
    messages[row.id]=(kind,AlarmResponse.model_validate(public_alarm(row)).model_dump(mode='json'))
    from app.services.notifications import recipients
    db.info.setdefault('alarm_recipients', {})[row.id] = recipients(db, device_id=row.device_id, operation_id=row.cone_operation_id)


@event.listens_for(Session,'after_commit')
def committed(db):
    if db.in_nested_transaction(): return
    from app.realtime.hub import hub
    from app.services.notifications import deliver
    alarm_targets = db.info.pop('alarm_recipients', {})
    status_targets = db.info.pop('status_recipients', {})
    for kind,value in db.info.pop('alarm_notifications',{}).values():
        hub.publish(kind,{'alarm':value})
        deliver(kind, {'alarm':value}, alarm_targets.get(value.get('id'), []))
    for value in db.info.pop('status_notifications',{}).values():
        hub.publish('device_status_updated',value)
        deliver('device_status_updated', value, status_targets.get(value['device']['id'], []))


@event.listens_for(Session,'after_rollback')
def rolled_back(db):
    db.info.pop('alarm_notifications',None)
    db.info.pop('status_notifications',None)
    db.info.pop('alarm_recipients',None)
    db.info.pop('status_recipients',None)


def queue_status(db,device,status):
    from fastapi.encoders import jsonable_encoder
    from app.services.serializers import public_device,public_status
    db.flush()
    db.info.setdefault('status_notifications',{})[device.id]=jsonable_encoder({'device':public_device(device),'status':public_status(db,status)})
    from app.services.notifications import recipients
    db.info.setdefault('status_recipients', {})[device.id] = recipients(db, device_id=device.id)


def condition_key(device_id,kind,context):
    values=[device_id,kind,context.get('event_id'),context.get('cone_operation_id'),context.get('triangle_task_id')]
    return hashlib.sha256(json.dumps(values,separators=(',',':')).encode()).hexdigest()


def apply_observation(db,device,observation,context=None,*,strict=False,description=None):
    context=context or {}
    key=condition_key(device.id,observation.alarm_type,context)
    row=db.scalar(select(Alarm).where(Alarm.condition_key==key).order_by(Alarm.id.desc()).limit(1))
    previous_source=row.details.get('evidence',{}).get(observation.source) if row is not None else None
    source_time=datetime.fromisoformat(previous_source['observed_at'].replace('Z','+00:00')) if previous_source else None
    if source_time is not None and observation.observed_at<source_time:
        if strict: raise APIError(409,'STALE_ALARM_REPORT','旧异常采样不能覆盖更新证据')
        return row
    if row is None or (row.status in {'resolved','closed'} and observation.active is True):
        if observation.active is not True: return row
        now=datetime.now(timezone.utc)
        row=Alarm(alarm_code='Alarm-'+secrets.token_hex(12),alarm_type=observation.alarm_type,
                  severity='high' if observation.alarm_type in {'cone_tilted','cone_displaced','triangle_out_of_area','master_control_link_lost'} else 'medium',
                  device_id=device.id,event_id=context.get('event_id'),cone_operation_id=context.get('cone_operation_id'),
                  triangle_task_id=context.get('triangle_task_id'),status='open',revision=1,title=TITLES[observation.alarm_type],
                  description=safe(description),details={'evidence':{}},observed_at=observation.observed_at,
                  created_at=now,updated_at=now,condition_key=key,condition_active=True,
                  condition_observed_at=observation.observed_at)
        db.add(row); db.flush()
        created=True
    else:
        created=False
        if row.status=='closed': return row
    evidence=dict(row.details.get('evidence',{}))
    previous=evidence.get(observation.source)
    if not created and previous is None and observation.active is not True:
        # Optional, never-observed channels must not prevent another channel's recovery.
        return row
    entry=safe({'active':observation.active,'observed_at':observation.observed_at,**observation.evidence})
    evidence[observation.source]=entry
    active=aggregate(evidence)
    old=row.status
    row.condition_active=active
    row.condition_observed_at=max(row.condition_observed_at,observation.observed_at)
    row.details={'evidence':evidence}
    # Unknown is neither resolved nor permission to resume local movement.
    if active is False and row.status in {'open','acknowledged'}:
        row.status='resolved'; row.resolved_at=datetime.now(timezone.utc)
    meaningful=previous is None or {k:v for k,v in previous.items() if k!='observed_at'}!={k:v for k,v in entry.items() if k!='observed_at'} or old!=row.status
    if created or meaningful:
        if not created: row.revision+=1
        row.updated_at=datetime.now(timezone.utc)
        if created or old!=row.status:
            record(db,'alarm_created' if created else 'alarm_resolved','alarm',row.id,event_id=row.event_id,
                   details={'old_status':None if created else old,'new_status':row.status,'device_id':device.id,
                            'cone_operation_id':row.cone_operation_id,'triangle_task_id':row.triangle_task_id,
                            'alarm_type':row.alarm_type})
        queue(db,row,'alarm_created' if created else 'alarm_updated')
    return row


def context_for_device(db,device,member=None,task=None):
    member=member or db.scalar(select(ConeOperationDevice).where(ConeOperationDevice.device_id==device.id,
                              ConeOperationDevice.operation_status.in_(CONE_ACTIVE)))
    if member is not None:
        operation=db.get(ConeOperation,member.operation_id)
        member.effective_follow_spacing_m=member.follow_spacing_m if member.follow_spacing_m is not None else operation.default_follow_spacing_m
        return {'event_id':operation.event_id,'cone_operation_id':operation.id},member,None
    task=task or db.scalar(select(TriangleTask).where(TriangleTask.device_id==device.id,TriangleTask.task_status.in_(TRIANGLE_ACTIVE)))
    return ({'event_id':task.event_id,'triangle_task_id':task.id} if task else {}),None,task


def evaluate_device(db,device,status=None,member=None,task=None,*,now=None):
    if not isinstance(getattr(db,'info',None),dict): return
    context,member,task=context_for_device(db,device,member,task)
    status=status if status is not None else db.get(DeviceStatus,device.id)
    settings=policy(); now=now or datetime.now(timezone.utc)
    if status is not None and status.last_heartbeat_at:
        status.online_status='online' if fresh(status.last_heartbeat_at,now) else 'offline'
    for observation in observations(device,status,member,task,now=now,settings=settings):
        apply_observation(db,device,observation,context)
        # Physical device measurements remain relevant after a task ends. Preserve
        # the original association while recovering its existing evidence channel.
        if observation.source in {'heartbeat','battery','position','status-warning'}:
            pending=db.scalars(select(Alarm).where(Alarm.device_id==device.id,
                               Alarm.alarm_type==observation.alarm_type,
                               Alarm.status.in_(['open','acknowledged']))).all()
            current_key=condition_key(device.id,observation.alarm_type,context)
            for alarm in pending:
                if alarm.condition_key!=current_key and observation.source in alarm.details.get('evidence',{}):
                    old_context={name:getattr(alarm,name) for name in ['event_id','cone_operation_id','triangle_task_id']}
                    apply_observation(db,device,observation,old_context)


def validate_context(db,device,data):
    context={'event_id':data.event_id,'cone_operation_id':data.cone_operation_id,'triangle_task_id':data.triangle_task_id}
    if data.cone_operation_id is not None:
        member=db.scalar(select(ConeOperationDevice).where(ConeOperationDevice.operation_id==data.cone_operation_id,
                         ConeOperationDevice.device_id==device.id))
        if member is None: raise APIError(403,'CONE_DEVICE_MISMATCH','设备不能报告其他作业的异常')
        operation=db.get(ConeOperation,data.cone_operation_id)
        if data.event_id is not None and data.event_id!=operation.event_id: raise APIError(409,'ALARM_EVENT_MISMATCH','事件关联与作业不一致')
        context['event_id']=operation.event_id
    elif data.triangle_task_id is not None:
        task=db.get(TriangleTask,data.triangle_task_id)
        if task is None or task.device_id!=device.id: raise APIError(403,'TASK_DEVICE_MISMATCH','设备不能报告其他任务的异常')
        if data.event_id is not None and data.event_id!=task.event_id: raise APIError(409,'ALARM_EVENT_MISMATCH','事件关联与任务不一致')
        context['event_id']=task.event_id
    elif data.event_id is not None:
        if not db.scalar(select(TriangleTask.id).where(TriangleTask.device_id==device.id,TriangleTask.event_id==data.event_id).limit(1)) and not db.scalar(select(ConeOperationDevice.id).join(ConeOperation).where(ConeOperationDevice.device_id==device.id,ConeOperation.event_id==data.event_id).limit(1)):
            raise APIError(403,'ALARM_EVENT_MISMATCH','设备与该事件无关联')
    if (data.alarm_type.startswith('triangle_') and device.device_type!='triangle') or (data.alarm_type in {'cone_tilted','cone_displaced','cone_rejoin_failed'} and device.device_type=='triangle') or (data.alarm_type=='master_control_link_lost' and device.device_type!='master_cone') or (data.alarm_type=='slave_follow_lost' and device.device_type!='slave_cone'):
        raise APIError(422,'INVALID_ALARM_DEVICE','异常类型与设备类型不一致')
    return context


def report_alarm(db,device,data):
    now=datetime.now(timezone.utc); sampled=data.observed_at.astimezone(timezone.utc)
    if sampled>now+timedelta(minutes=5): raise APIError(422,'FUTURE_ALARM_TIME','异常采样时间超出允许偏差')
    key=hashlib.sha256(f'{device.id}:{data.sample_id}'.encode()).hexdigest()
    values=data.model_dump(mode='json'); values['observed_at']=sampled.isoformat()
    digest=hashlib.sha256(json.dumps(values,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    previous=db.scalar(select(OperationLog).where(OperationLog.idempotency_key==key))
    if previous:
        if previous.payload_fingerprint!=digest: raise APIError(409,'ALARM_REPORT_CONFLICT','采样编号已用于不同异常报告')
        return db.get(Alarm,previous.resource_id)
    if data.alarm_type in SERVER_ONLY: raise APIError(422,'RULE_ALARM_REQUIRED','该告警须由云端规则与有效测量产生')
    context=validate_context(db,device,data)
    if not data.active and not fresh(sampled,now): raise APIError(422,'STALE_ALARM_RECOVERY','过期采样不能证明条件已解除')
    observation=Observation(data.alarm_type,data.active,'device-report',sampled,{'rule_version':'phase8-v1'})
    row=apply_observation(db,device,observation,context,strict=True,description=data.description)
    if row is None: raise APIError(404,'ALARM_NOT_FOUND','尚无对应异常记录')
    if not data.active:
        # An explicit, authenticated recovery for this exact condition is field
        # evidence, including after a task ends. It can supersede earlier local
        # condition reports, but never newer evidence or measured server rules.
        for source,entry in list(row.details.get('evidence',{}).items()):
            if source not in {'task','member','control-link','follow-link','status-warning'}: continue
            if sampled<datetime.fromisoformat(entry['observed_at'].replace('Z','+00:00')): continue
            proof={key:value for key,value in entry.items() if key not in {'active','observed_at'}}
            proof['recovery_evidence']='explicit-device-report'
            row=apply_observation(db,device,Observation(data.alarm_type,False,source,sampled,proof),context)
    record(db,'alarm_report','alarm',row.id,event_id=row.event_id,details={'alarm_type':row.alarm_type,'active':data.active},
           idempotency_key=key,payload_fingerprint=digest)
    db.commit(); db.refresh(row)
    return row


def transition_alarm(db,identifier,action,data):
    row=db.get(Alarm,identifier)
    if row is None: raise APIError(404,'ALARM_NOT_FOUND','告警不存在')
    # Same device -> alarm order as status/position reports and the sweeper.
    db.scalar(select(Device).where(Device.id==row.device_id).with_for_update())
    row=db.scalar(select(Alarm).where(Alarm.id==identifier).with_for_update().execution_options(populate_existing=True))
    if row.revision!=data.expected_revision: raise APIError(409,'STALE_ALARM_REVISION','告警已变化，请刷新后重试')
    target={'acknowledge':'acknowledged','resolve':'resolved','close':'closed'}[action]
    if row.status==target: return row
    allowed={'acknowledge':{'open'},'resolve':{'open','acknowledged'},'close':{'resolved'}}
    if row.status not in allowed[action]: raise APIError(409,'INVALID_ALARM_TRANSITION','告警状态不允许此操作')
    if action=='resolve' and (row.condition_active is not False or not fresh(row.condition_observed_at,datetime.now(timezone.utc))):
        raise APIError(409,'ALARM_CONDITION_ACTIVE','缺少有效恢复证据，确认说明不能代替现场恢复')
    old=row.status; now=datetime.now(timezone.utc)
    row.status=target; row.revision+=1; row.updated_at=now
    setattr(row,{'acknowledge':'acknowledged_at','resolve':'resolved_at','close':'closed_at'}[action],now)
    record(db,'alarm_'+action,'alarm',row.id,event_id=row.event_id,description=data.description,
           details={'old_status':old,'new_status':target,'device_id':row.device_id,
                    'cone_operation_id':row.cone_operation_id,'triangle_task_id':row.triangle_task_id,'alarm_type':row.alarm_type})
    queue(db,row); db.commit(); db.refresh(row)
    return row
