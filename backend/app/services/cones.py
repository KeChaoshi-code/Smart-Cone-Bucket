"""Persist local operation results. No commands to motors or App control links."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from geoalchemy2 import Geography, WKTElement
from sqlalchemy import cast, func, select

from app.core.errors import APIError
from app.models import ConeOperation, ConeOperationDevice, ConeOperationHistory, Device, DevicePosition, DeviceStatus, Event
from app.services.cone_rules import ACTIVE, EXCEPTIONS, TERMINAL, next_member, next_operation, observed_geometry
from app.services.audit import record
from app.services.alarms import evaluate_device

CONFIGURABLE = {'created','grouping'}


def lock_operation(db, operation_id):
    operation = db.scalar(select(ConeOperation).where(ConeOperation.id == operation_id).with_for_update().execution_options(populate_existing=True))
    if operation is None: raise APIError(404,'CONE_OPERATION_NOT_FOUND','锥桶作业不存在')
    return operation


def member_rows(db, operation_id):
    return list(db.scalars(select(ConeOperationDevice).where(ConeOperationDevice.operation_id == operation_id)
                           .order_by(ConeOperationDevice.sequence_no).execution_options(populate_existing=True)))


def lock_device(db, device_id):
    device = db.scalar(select(Device).where(Device.id == device_id).with_for_update().execution_options(populate_existing=True))
    if device is None: raise APIError(404,'DEVICE_NOT_FOUND','设备不存在')
    from app.models import CooperationPlan
    for plan in db.scalars(select(CooperationPlan).where(CooperationPlan.state.not_in(['completed', 'aborted', 'cancelled']))):
        if any(n['target_device_code'] == device.device_code for n in plan.data['nodes']):
            raise APIError(409, 'CONE_DEVICE_OCCUPIED', '设备已参与App/Web协同布设任务')
    return device


def require_device(device, role):
    if not device.enabled or device.device_type != {'master':'master_cone','slave':'slave_cone'}[role]:
        raise APIError(409,'INVALID_CONE_DEVICE','编组需要对应主从类型且已启用的锥桶')


def require_revision(actual, expected, retry=False):
    if expected not in ({actual,actual-1} if retry else {actual}):
        raise APIError(409,'STALE_CONE_REVISION','作业或成员已变化，请读取最新版本后再提交')


def audit(db, operation, actor, action, *, device_id=None, old=None, new=None, confirmation_id=None, details=None):
    db.add(ConeOperationHistory(operation_id=operation.id,device_id=device_id,actor_type=actor[0],actor_id=actor[1],
                                action=action,old_status=old,new_status=new,confirmation_id=confirmation_id,details=details or {}))
    record(db,action,'cone_operation',operation.id,actor=actor,event_id=operation.event_id,
           details={'device_id':device_id,'old_status':old,'new_status':new,**(details or {})})


def commit(db, operation):
    operation.revision += 1
    db.commit(); db.refresh(operation)
    return operation


def create_operation(db, data, actor):
    master = lock_device(db,data.master_device_id); require_device(master,'master')
    if db.scalar(select(ConeOperationDevice.id).where(ConeOperationDevice.device_id==master.id,ConeOperationDevice.operation_status.in_(ACTIVE)).limit(1)) is not None:
        raise APIError(409,'CONE_DEVICE_OCCUPIED','主锥桶已参与其他活动作业')
    event = db.scalar(select(Event).where(Event.id==data.event_id).with_for_update())
    if event is None: raise APIError(404,'EVENT_NOT_FOUND','道路事件不存在')
    if event.event_status in {'closed','invalid'}: raise APIError(409,'EVENT_TERMINAL','不能关联已结束事件')
    operation = ConeOperation(**data.model_dump(),operation_status='created',revision=1)
    db.add(operation); db.flush()
    db.add(ConeOperationDevice(operation_id=operation.id,operation_status='created',master_device_id=master.id,
                              device_id=master.id,role='master',sequence_no=0))
    audit(db,operation,actor,'created',new='created',details={'default_follow_spacing_m':data.default_follow_spacing_m,'speed_limit_mps':data.speed_limit_mps})
    db.commit(); db.refresh(operation)
    return operation


def patch_operation(db, operation_id, data, actor):
    operation = lock_operation(db,operation_id); require_revision(operation.revision,data.expected_revision)
    values = data.model_dump(exclude_unset=True,exclude={'expected_revision'})
    if operation.operation_status in TERMINAL: raise APIError(409,'CONE_OPERATION_TERMINAL','已结束作业不能修改')
    if values.keys() & {'default_follow_spacing_m','speed_limit_mps'} and operation.operation_status not in CONFIGURABLE:
        raise APIError(409,'CONE_GROUP_FROZEN','就绪后不能改编组间距或速度限值')
    for key,value in values.items(): setattr(operation,key,value)
    if values.keys() & {'default_follow_spacing_m','speed_limit_mps'}:
        for row in member_rows(db,operation_id):
            row.report_received_at=None; row.last_report_fingerprint=None; row.revision+=1
    if 'layout_label' in values: rebuild_geometry(db,operation)
    audit(db,operation,actor,'updated',details=values)
    return commit(db,operation)


def assign_device(db, operation_id, data, actor):
    operation = lock_operation(db,operation_id); require_revision(operation.revision,data.expected_revision)
    if operation.operation_status not in CONFIGURABLE: raise APIError(409,'CONE_GROUP_FROZEN','只能在创建或编组阶段调整设备')
    rows = member_rows(db,operation_id)
    # Parent first, sorted hardware second, consistently across cone writes.
    ids = sorted({operation.master_device_id,data.device_id})
    hardware = {device_id:lock_device(db,device_id) for device_id in ids}
    require_device(hardware[data.device_id],data.role)
    current = next((r for r in rows if r.device_id==data.device_id),None)
    if current is None and db.scalar(select(ConeOperationDevice.id).where(ConeOperationDevice.device_id==data.device_id,ConeOperationDevice.operation_status.in_(ACTIVE)).limit(1)) is not None:
        raise APIError(409,'CONE_DEVICE_OCCUPIED','该锥桶已参与其他活动作业')
    if data.role=='master':
        if current is None:
            old = next(r for r in rows if r.role=='master')
            db.delete(old); db.flush()
            operation.master_device_id=data.device_id; db.flush()  # FK cascades to slaves.
            db.add(ConeOperationDevice(operation_id=operation_id,operation_status=operation.operation_status,
                                      master_device_id=data.device_id,device_id=data.device_id,role='master',sequence_no=0))
        elif current.role!='master': raise APIError(409,'CONE_ROLE_CONFLICT','从锥桶不能直接改为主锥桶')
    else:
        slaves=[r for r in rows if r.role=='slave' and r.device_id!=data.device_id]
        if len(slaves)>=63 or data.sequence_no>len(slaves)+1: raise APIError(422,'INVALID_CONE_SEQUENCE','从锥桶顺序必须连续且最多 63 台')
        if current is None:
            current=ConeOperationDevice(operation_id=operation_id,operation_status=operation.operation_status,master_device_id=operation.master_device_id,
                                        device_id=data.device_id,role='slave',sequence_no=data.sequence_no)
            db.add(current)
        if current.role!='slave': raise APIError(409,'CONE_ROLE_CONFLICT','主锥桶不能加入从锥桶队列')
        slaves.insert(data.sequence_no-1,current)
        for index,row in enumerate(slaves,1): row.sequence_no=index; row.revision=(row.revision or 1)+1
        current.follow_spacing_m=data.follow_spacing_m
    db.flush()
    for row in member_rows(db,operation_id):
        row.report_received_at=None; row.last_report_fingerprint=None
    audit(db,operation,actor,'device-assigned',device_id=data.device_id,details={'role':data.role,'sequence_no':data.sequence_no,'follow_spacing_m':data.follow_spacing_m})
    return commit(db,operation)


def remove_device(db, operation_id, device_id, data, actor):
    operation=lock_operation(db,operation_id); require_revision(operation.revision,data.expected_revision)
    if operation.operation_status not in CONFIGURABLE: raise APIError(409,'CONE_GROUP_FROZEN','作业就绪后不能移除设备')
    rows=member_rows(db,operation_id); member=next((r for r in rows if r.device_id==device_id),None)
    if member is None: raise APIError(404,'CONE_MEMBER_NOT_FOUND','设备不属于本作业')
    if member.role=='master': raise APIError(409,'MASTER_REQUIRED','不能移除唯一主锥桶；请先明确替换主锥桶')
    lock_device(db,device_id); db.delete(member); db.flush()
    for index,row in enumerate((r for r in rows if r.role=='slave' and r.device_id!=device_id),1): row.sequence_no=index; row.revision+=1
    for row in rows:
        if row.device_id!=device_id: row.report_received_at=None; row.last_report_fingerprint=None
    audit(db,operation,actor,'device-removed',device_id=device_id)
    return commit(db,operation)


def fresh_position(db, device_id, expected=None):
    status=db.get(DeviceStatus,device_id,populate_existing=True)
    now=datetime.now(timezone.utc)
    if not status or status.current_position is None or not status.position_recorded_at or not status.last_heartbeat_at:
        raise APIError(409,'CONE_POSITION_REQUIRED','确认需要设备最近实际位置')
    if now-status.last_heartbeat_at>timedelta(seconds=120) or now-status.position_recorded_at>timedelta(seconds=120) or status.position_recorded_at>now+timedelta(minutes=5):
        raise APIError(409,'CONE_POSITION_STALE','设备实际位置超过两分钟，请先同步现场位置')
    if expected is not None and expected.astimezone(timezone.utc)!=status.position_recorded_at:
        raise APIError(409,'CONE_POSITION_CHANGED','设备位置已变化，请读取最新位置后确认')
    return status


def transition_operation(db, operation_id, action, data, actor):
    operation=lock_operation(db,operation_id); require_revision(operation.revision,data.expected_revision)
    try: target=next_operation(operation.operation_status,action,operation.paused_from)
    except ValueError: raise APIError(409,'INVALID_CONE_TRANSITION','当前作业状态不允许该操作') from None
    rows=member_rows(db,operation_id)
    if target in {'grouping','ready','active'}:
        if len(rows)<2 or [r.sequence_no for r in rows]!=list(range(len(rows))):
            raise APIError(409,'CONE_GROUP_INCOMPLETE','需要一个主锥桶及连续排序的从锥桶')
        for row in sorted(rows,key=lambda r:r.device_id): require_device(lock_device(db,row.device_id),row.role)
        event=db.scalar(select(Event).where(Event.id==operation.event_id).with_for_update())
        if event.event_status in {'closed','invalid'}: raise APIError(409,'EVENT_TERMINAL','关联事件已结束')
    if action in {'mark-ready','start'}:
        now=datetime.now(timezone.utc)
        for row in rows:
            if row.device_operation_status!='assigned' or not row.report_received_at or row.report_received_at<operation.started_at or now-row.report_received_at>timedelta(seconds=120):
                raise APIError(409,'CONE_MEMBERS_NOT_READY','设备须在本次编组期间完成有效状态同步')
            fresh_position(db,row.device_id)
    if target=='completed' and any(row.device_operation_status!='returned' for row in rows):
        raise APIError(409,'CONE_NOT_RETURNED','主从设备尚未全部确认回收完成')
    if action in {'pause','fail'} and not data.reason: raise APIError(422,'CONE_REASON_REQUIRED','暂停或失败需要说明现场原因')
    old=operation.operation_status; now=datetime.now(timezone.utc)
    if target=='paused': operation.paused_from=old
    elif old=='paused': operation.paused_from=None
    operation.failure_reason=data.reason
    if action=='start-grouping': operation.started_at=now
    if action=='start' and operation.active_at is None: operation.active_at=now
    if target=='returning' and operation.returning_at is None:
        rebuild_geometry(db,operation); operation.returning_at=now
    if target in TERMINAL: operation.completed_at=now
    operation.operation_status=target
    audit(db,operation,actor,action,old=old,new=target,details={'local_result_confirmed':True,'reason':data.reason})
    return commit(db,operation)


def fingerprint(data):
    values=data.model_dump(mode='json',exclude={'expected_revision'})
    # Preserve retry fingerprints of pre-Phase-8 packets without measurements.
    for field in ['control_mode','control_link_status','follow_link_status','actual_follow_spacing_m']:
        if values.get(field) is None: values.pop(field,None)
    for field in ('recorded_at','position_recorded_at'):
        value=getattr(data,field,None)
        if value is not None: values[field]=value.astimezone(timezone.utc).isoformat()
    return hashlib.sha256(json.dumps(values,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def confirm_local_result(db, operation_id, device_id, action, data, actor):
    operation=lock_operation(db,operation_id)
    digest=fingerprint(data)
    previous=db.scalar(select(ConeOperationHistory).where(ConeOperationHistory.operation_id==operation_id,ConeOperationHistory.confirmation_id==data.confirmation_id))
    if previous is not None:
        if (previous.device_id,previous.action,previous.actor_type,previous.actor_id,previous.details.get('fingerprint'))!=(device_id,action,*actor,digest):
            raise APIError(409,'CONE_CONFIRMATION_CONFLICT','确认编号已用于不同操作或结果')
        return operation,False
    row=db.scalar(select(ConeOperationDevice).where(ConeOperationDevice.operation_id==operation_id,ConeOperationDevice.device_id==device_id))
    if row is None: raise APIError(403,'CONE_DEVICE_MISMATCH','设备不属于本作业')
    if row.role!='slave': raise APIError(409,'SLAVE_CONFIRMATION_REQUIRED','驻车与重新入队只适用于从锥桶')
    require_revision(row.revision,data.expected_revision)
    require_device(lock_device(db,device_id),'slave')
    old=row.device_operation_status
    if action=='park-confirmed':
        if operation.operation_status!='active' or old not in {'following','parked','tilted','displaced'}:
            raise APIError(409,'INVALID_PARK_CONFIRMATION','只能同步活动作业中的本地驻车结果')
        status=fresh_position(db,device_id,data.position_recorded_at)
        row.parked_position=status.current_position; row.parked_recorded_at=status.position_recorded_at
        row.parked_at=datetime.now(timezone.utc); row.device_operation_status='parked'
    else:
        if operation.operation_status!='returning' or old!='parked':
            raise APIError(409,'INVALID_REJOIN_CONFIRMATION','回收阶段只有已驻车从桶可重新入队')
        fresh_position(db,device_id,data.position_recorded_at)
        row.device_operation_status='rejoining'; row.rejoined_at=datetime.now(timezone.utc)
    row.failure_reason=None; row.state_before_exception=None; row.last_report_fingerprint=None; row.revision+=1
    db.flush(); rebuild_geometry(db,operation)
    point=db.execute(select(func.ST_X(ConeOperationDevice.parked_position),func.ST_Y(ConeOperationDevice.parked_position)).where(ConeOperationDevice.id==row.id)).one()
    audit(db,operation,actor,action,device_id=device_id,old=old,new=row.device_operation_status,confirmation_id=data.confirmation_id,
          details={'fingerprint':digest,'local_result_confirmed':True,'parked_coordinates':list(point),'position_recorded_at':row.parked_recorded_at.isoformat() if row.parked_recorded_at else None})
    return commit(db,operation),True


def sync_status(db, data, device):
    operation=lock_operation(db,data.operation_id)
    row=db.scalar(select(ConeOperationDevice).where(ConeOperationDevice.operation_id==operation.id,ConeOperationDevice.device_id==device.id))
    if row is None: raise APIError(403,'CONE_DEVICE_MISMATCH','设备不属于本作业')
    digest=fingerprint(data)
    if row.last_report_fingerprint==digest and row.device_operation_status==data.device_operation_status:
        require_revision(row.revision,data.expected_revision,retry=True)
        return operation,False
    require_revision(row.revision,data.expected_revision)
    sampled=data.recorded_at.astimezone(timezone.utc)
    if sampled>datetime.now(timezone.utc)+timedelta(minutes=5): raise APIError(422,'FUTURE_REPORT_TIME','状态采集时间超过允许偏差')
    if row.report_recorded_at is not None and sampled<=row.report_recorded_at: raise APIError(409,'STALE_CONE_REPORT','旧采集时间不能覆盖较新的成员状态')
    expected_spacing=row.follow_spacing_m if row.follow_spacing_m is not None else operation.default_follow_spacing_m
    if (row.role=='master' and (data.follow_link_status is not None or data.actual_follow_spacing_m is not None)) or (row.role=='slave' and (data.control_mode is not None or data.control_link_status is not None)):
        raise APIError(422,'INVALID_CONE_MEASUREMENT','主从设备不能上报对方专属控制/跟随测量')
    if (data.sequence_no is not None and data.sequence_no!=row.sequence_no) or (data.follow_spacing_m is not None and (row.role!='slave' or data.follow_spacing_m!=expected_spacing)):
        raise APIError(409,'CONE_CONFIGURATION_MISMATCH','上报顺序或间距与已登记编组不一致')
    try: target=next_member(row.device_operation_status,data.device_operation_status,operation.operation_status,row.state_before_exception)
    except ValueError: raise APIError(409,'INVALID_CONE_MEMBER_TRANSITION','成员状态不允许该同步；驻车与入队需专用确认') from None
    if target=='parked' and row.role=='master': raise APIError(409,'SLAVE_CONFIRMATION_REQUIRED','主锥桶不使用从桶驻车状态')
    if target=='parked':
        status=fresh_position(db,device.id)
        if row.parked_position is None: raise APIError(409,'PARK_EVIDENCE_REQUIRED','缺少此前实际驻车确认')
        distance=db.scalar(select(func.ST_Distance(cast(DeviceStatus.current_position,Geography(srid=4326)),cast(ConeOperationDevice.parked_position,Geography(srid=4326))))
                           .select_from(DeviceStatus).join(ConeOperationDevice,ConeOperationDevice.device_id==DeviceStatus.device_id)
                           .where(ConeOperationDevice.id==row.id))
        if distance>2: raise APIError(409,'PARK_POSITION_CHANGED','恢复驻车状态前需回到确认点两米内或重新人工确认')
    old=row.device_operation_status
    if target in EXCEPTIONS and old not in EXCEPTIONS: row.state_before_exception=old
    elif target not in EXCEPTIONS: row.state_before_exception=None
    row.device_operation_status=target; row.failure_reason=data.failure_reason
    row.report_recorded_at=sampled; row.report_received_at=datetime.now(timezone.utc)
    row.communication_quality=data.communication_quality; row.position_accuracy=data.position_accuracy
    old_mode=row.control_mode
    for field in ['control_mode','control_link_status','follow_link_status','actual_follow_spacing_m']:
        setattr(row,field,getattr(data,field))
    if data.control_mode=='manual_app' and old_mode!='manual_app' or data.control_mode=='idle' and old_mode=='manual_app':
        audit(db,operation,('device',device.id),'control_session_started' if data.control_mode=='manual_app' else 'control_session_ended',device_id=device.id,
              details={'control_mode':data.control_mode})
    row.last_report_fingerprint=digest; row.revision+=1
    if target=='returned' and row.returned_at is None:
        fresh_position(db,device.id); row.returned_at=datetime.now(timezone.utc)
    db.flush(); rebuild_geometry(db,operation)
    if old!=target: audit(db,operation,('device',device.id),'member-status',device_id=device.id,old=old,new=target,details={'reason':data.failure_reason})
    evaluate_device(db,device,member=row)
    return commit(db,operation),True


def master_track_query(operation, start_time=None, end_time=None):
    query=select(DevicePosition).where(DevicePosition.device_id==operation.master_device_id)
    if operation.started_at is None: return query.where(False)
    lower=max(filter(None,(operation.started_at,start_time)))
    upper=min(filter(None,(operation.completed_at,end_time,datetime.now(timezone.utc))))
    return query.where(DevicePosition.recorded_at>=lower,DevicePosition.recorded_at<=upper)


def rebuild_geometry(db, operation):
    # During/after recovery keep the observed deployment snapshot for history.
    if operation.returning_at is not None: return
    if operation.operation_status not in {'created','grouping','ready','active','paused'}: return
    points=[tuple(row) for row in db.execute(select(func.ST_X(ConeOperationDevice.parked_position),func.ST_Y(ConeOperationDevice.parked_position))
            .where(ConeOperationDevice.operation_id==operation.id,ConeOperationDevice.device_operation_status=='parked',ConeOperationDevice.parked_position.is_not(None))
            .order_by(ConeOperationDevice.sequence_no))]
    closed=False
    if operation.layout_label=='enclosure' and len(points)>=3 and operation.started_at:
        query=master_track_query(operation).with_only_columns(func.ST_X(DevicePosition.position),func.ST_Y(DevicePosition.position))
        track=[tuple(row) for row in db.execute(query.order_by(DevicePosition.recorded_at,DevicePosition.id).limit(1001))]
        # A bounded, complete observed loop is required. Stationary samples do
        # not prove enclosure. Longer tracks need later dedicated processing.
        if 3<=len(track)<=1000 and len(set(track))>=3:
            first=func.ST_SetSRID(func.ST_MakePoint(*track[0]),4326)
            last=func.ST_SetSRID(func.ST_MakePoint(*track[-1]),4326)
            closing=db.scalar(select(func.ST_Distance(cast(first,Geography(srid=4326)),cast(last,Geography(srid=4326)))))
            span=db.scalar(master_track_query(operation).with_only_columns(func.max(func.ST_Distance(cast(DevicePosition.position,Geography(srid=4326)),cast(first,Geography(srid=4326))))))
            closed=closing<=2 and span is not None and span>=5
    shape=observed_geometry(points,enclosure=operation.layout_label=='enclosure',track_closed=closed)
    def valid(wkt):
        geometry=func.ST_GeomFromText(wkt,4326)
        return bool(db.scalar(select(func.ST_IsValid(geometry)&func.ST_IsSimple(geometry)&~func.ST_IsEmpty(geometry))))
    if shape and not valid(shape):
        shape=observed_geometry(points)
        if shape and not valid(shape): shape=None
    operation.actual_geometry=WKTElement(shape,srid=4326) if shape else None
    operation.geometry_recorded_at=datetime.now(timezone.utc)


OP_FIELDS=['id','operation_code','name','event_id','master_device_id','operation_status','revision','default_follow_spacing_m','speed_limit_mps','layout_label',
           'paused_from','failure_reason','created_at','updated_at','started_at','active_at','returning_at','completed_at','geometry_recorded_at']
MEMBER_FIELDS=['id','operation_id','device_id','role','sequence_no','follow_spacing_m','device_operation_status','revision','parked_at','parked_recorded_at',
               'rejoined_at','returned_at','report_recorded_at','report_received_at','communication_quality','position_accuracy','failure_reason','created_at','updated_at']
MEMBER_FIELDS.extend(['control_mode','control_link_status','follow_link_status','actual_follow_spacing_m'])


def public_operations(db, ids):
    ids=list(ids)
    if not ids: return []
    by_id={}
    query=select(ConeOperation,func.ST_AsGeoJSON(ConeOperation.actual_geometry),ConeOperationDevice,func.ST_AsGeoJSON(ConeOperationDevice.parked_position))
    query=query.outerjoin(ConeOperationDevice,ConeOperationDevice.operation_id==ConeOperation.id).where(ConeOperation.id.in_(ids))
    query=query.order_by(ConeOperation.id,ConeOperationDevice.sequence_no).execution_options(populate_existing=True)
    # One joined statement gives lifecycle/region/members the same snapshot.
    for operation,geometry,member,parked in db.execute(query):
        if operation.id not in by_id:
            item={field:getattr(operation,field) for field in OP_FIELDS}
            item.update(actual_geometry=json.loads(geometry) if geometry else None,members=[]); by_id[operation.id]=item
        if member is not None:
            item={field:getattr(member,field) for field in MEMBER_FIELDS}
            item.update(parked_position=json.loads(parked) if parked else None,
                        effective_follow_spacing_m=(member.follow_spacing_m if member.follow_spacing_m is not None else operation.default_follow_spacing_m) if member.role=='slave' else None)
            by_id[operation.id]['members'].append(item)
    return [by_id[operation_id] for operation_id in ids if operation_id in by_id]


def public_operation(db, operation_id):
    values=public_operations(db,[operation_id])
    if not values: raise APIError(404,'CONE_OPERATION_NOT_FOUND','锥桶作业不存在')
    return values[0]
