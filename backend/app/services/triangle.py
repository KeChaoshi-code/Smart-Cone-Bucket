import json
from datetime import datetime, timezone, timedelta
from geoalchemy2 import Geography
from geoalchemy2.elements import WKTElement
from sqlalchemy import cast, func, select
from app.core.errors import APIError
from app.models import Device, DeviceStatus, Event, TriangleTask
from app.services.triangle_rules import next_task_status
from app.services.audit import record
from app.services.alarms import evaluate_device

def get_task(db, task_id):
    task = db.get(TriangleTask, task_id)
    if task is None: raise APIError(404, 'TASK_NOT_FOUND', '三角牌任务不存在')
    return task

def lock_task(db, task_id, device=None):
    task = get_task(db, task_id)
    if device is not None and task.device_id != device.id:
        raise APIError(403, 'TASK_DEVICE_MISMATCH', '设备不能确认其他设备的任务')
    # Same lock order as ingest: device first, then task. Reload the task after locking.
    db.scalar(select(Device).where(Device.id == task.device_id).with_for_update())
    return db.scalar(select(TriangleTask).where(TriangleTask.id == task_id).with_for_update().execution_options(populate_existing=True))

def create_task(db, data):
    device = db.scalar(select(Device).where(Device.id == data.device_id).with_for_update())
    if device is None: raise APIError(404, 'DEVICE_NOT_FOUND', '设备不存在')
    if device.device_type != 'triangle' or not device.enabled:
        raise APIError(409, 'INVALID_TRIANGLE_DEVICE', '任务需要启用的三角警示牌')
    event = db.scalar(select(Event).where(Event.id == data.event_id).with_for_update())
    if event is None: raise APIError(404, 'EVENT_NOT_FOUND', '道路事件不存在')
    if event.event_status in {'closed','invalid'}:
        raise APIError(409, 'EVENT_TERMINAL', '不能为已结束事件创建任务')
    values = data.model_dump(exclude={'target_latitude','target_longitude'})
    task = TriangleTask(**values, target_position=WKTElement(f'POINT({data.target_longitude} {data.target_latitude})', srid=4326))
    db.add(task); db.flush()
    record(db,'created','triangle_task',task.id,event_id=task.event_id,
           details={'new_status':'created','device_id':task.device_id,'revision':task.revision,
                    'target_position':{'type':'Point','coordinates':[data.target_longitude,data.target_latitude]},
                    'target_distance_m':data.target_distance_m})
    db.commit(); db.refresh(task)
    return task

def transition_task(db, task_id, action, *, device=None, confirmation=None):
    task = lock_task(db, task_id, device)
    if confirmation is not None and task.task_status == action:
        if confirmation.expected_revision is not None and confirmation.expected_revision not in {task.revision, task.revision - 1}:
            raise APIError(409, 'STALE_TASK_REVISION', '重复确认的任务版本已过期')
        # A lost HTTP reply can be retried, including terminal confirmations.
        # Only an identical payload is idempotent; changed coordinates/reason conflict.
        if confirmation.failure_reason is not None and confirmation.failure_reason != task.failure_reason:
            raise APIError(409, 'CONFIRMATION_CONFLICT', '重复确认的异常说明不一致')
        if confirmation.actual_longitude is not None:
            actual = db.execute(select(func.ST_X(TriangleTask.actual_position), func.ST_Y(TriangleTask.actual_position)).where(TriangleTask.id == task.id)).one()
            if tuple(actual) != (confirmation.actual_longitude, confirmation.actual_latitude):
                raise APIError(409, 'CONFIRMATION_CONFLICT', '重复确认的实际位置不一致')
        return task, False
    if confirmation is not None and confirmation.expected_revision is not None and confirmation.expected_revision != task.revision:
        raise APIError(409, 'STALE_TASK_REVISION', '任务已变化，请读取最新状态后再确认')
    try: target = next_task_status(task.task_status, action, device=device is not None)
    except ValueError:
        raise APIError(409, 'INVALID_TASK_TRANSITION', '当前任务状态不允许该操作') from None
    now = datetime.now(timezone.utc)
    if action == 'start' and device is None:
        hardware = db.get(Device, task.device_id)
        status = db.get(DeviceStatus, task.device_id)
        event = db.scalar(select(Event).where(Event.id == task.event_id).with_for_update())
        if not hardware.enabled or event.event_status in {'closed','invalid'}:
            raise APIError(409, 'TASK_NOT_STARTABLE', '设备已停用或关联事件已结束')
        if status is None or status.online_status != 'online' or not status.last_heartbeat_at or now - status.last_heartbeat_at > timedelta(seconds=120):
            raise APIError(409, 'DEVICE_OFFLINE', '设备缺少最近两分钟内的在线心跳')
        if status.battery is None or status.battery < 20:
            raise APIError(409, 'LOW_BATTERY', '启动任务需要设备电量至少 20%')
        task.started_at = now
    if confirmation is not None:
        if confirmation.actual_longitude is not None:
            task.actual_position = WKTElement(f'POINT({confirmation.actual_longitude} {confirmation.actual_latitude})', srid=4326)
        if confirmation.failure_reason is not None: task.failure_reason = confirmation.failure_reason
    if target == 'deployed': task.deployed_at = now
    if target == 'return_requested' and task.return_requested_at is None: task.return_requested_at = now
    if target == 'completed': task.returned_at = now; task.completed_at = now
    if target in {'rejected','aborted','failed'}: task.completed_at = now
    task.revision += 1
    old=task.task_status
    task.task_status = target
    record(db,action,'triangle_task',task.id,event_id=task.event_id,
           actor=('device',device.id) if device is not None else None,
           description=confirmation.failure_reason if confirmation is not None else None,
           details={'old_status':old,'new_status':target,'device_id':task.device_id,'revision':task.revision,
                    'actual_position':{'type':'Point','coordinates':[confirmation.actual_longitude,confirmation.actual_latitude]}
                    if confirmation is not None and confirmation.actual_longitude is not None else None})
    db.flush()
    evaluate_device(db,db.get(Device,task.device_id),task=task)
    db.commit(); db.refresh(task)
    return (task, True) if confirmation is not None else task

TASK_FIELDS = ['revision','id','task_code','device_id','event_id','road_scene','traffic_direction','target_distance_m','task_status','created_at','started_at','deployed_at','return_requested_at','returned_at','completed_at','failure_reason']

def task_projection():
    # One query for every page: spatial values and task fields share a snapshot.
    return select(TriangleTask,
        func.ST_AsGeoJSON(TriangleTask.target_position),
        func.ST_AsGeoJSON(TriangleTask.actual_position),
        func.ST_Distance(cast(TriangleTask.target_position, Geography(srid=4326)), cast(TriangleTask.actual_position, Geography(srid=4326))),
        func.ST_Distance(cast(TriangleTask.target_position, Geography(srid=4326)), cast(Event.location, Geography(srid=4326))),
    ).join(Event, Event.id == TriangleTask.event_id).execution_options(populate_existing=True)

def public_task_row(row):
    task, target, actual, error, event_distance = row
    result = {name: getattr(task, name) for name in TASK_FIELDS}
    result.update(target_position=json.loads(target), actual_position=json.loads(actual) if actual else None,
                  position_error_m=error, event_target_distance_m=event_distance)
    return result

def public_task(db, task):
    return public_task_row(db.execute(task_projection().where(TriangleTask.id == task.id)).one())
