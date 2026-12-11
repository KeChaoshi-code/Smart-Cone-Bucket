from datetime import datetime
from typing import Annotated,Literal
from fastapi import APIRouter,Query
from sqlalchemy import select, or_
from app.api.dependencies import Admin,DB,IngestDevice,Reader,Writer
from app.api.routes import ID,Offset,PageSize,validate_time_range
from app.core.errors import APIError
from app.models import Alarm,OperationLog,ConeOperation
from app.services.app_access import app_scoped,bound_device_id
from app.schemas.history import AlarmAction,AlarmReport,AlarmResponse,AlarmState,AlarmType,LogResponse,TaskHistoryResponse,TimelineResponse
from app.services.alarms import public_alarm,report_alarm,transition_alarm
from app.services.events import get_event
from app.services.triangle import get_task
from app.services.history import public_log,task_history,timeline

router=APIRouter(prefix='/api/v1',tags=['history-alarms'])
FilterID=Annotated[int,Query(gt=0,le=9223372036854775807)]
FilterText=Annotated[str,Query(min_length=1,max_length=64)]


@router.get('/alarms',response_model=list[AlarmResponse])
def alarms(user:Reader,db:DB,limit:PageSize=50,offset:Offset=0,status:AlarmState|None=None,alarm_type:AlarmType|None=None,
           device_id:FilterID|None=None,event_id:FilterID|None=None,cone_operation_id:FilterID|None=None,triangle_task_id:FilterID|None=None,
           start_time:datetime|None=None,end_time:datetime|None=None):
    validate_time_range(start_time,end_time)
    query=select(Alarm)
    if app_scoped(db):
        own=bound_device_id(db)
        query=query.where(or_(Alarm.device_id==own,Alarm.cone_operation_id.in_(select(ConeOperation.id).where(ConeOperation.master_device_id==own))))
    for name,value in [('status',status),('alarm_type',alarm_type),('device_id',device_id),('event_id',event_id),
                       ('cone_operation_id',cone_operation_id),('triangle_task_id',triangle_task_id)]:
        if value is not None: query=query.where(getattr(Alarm,name)==value)
    if start_time: query=query.where(Alarm.created_at>=start_time)
    if end_time: query=query.where(Alarm.created_at<=end_time)
    return [public_alarm(row) for row in db.scalars(query.order_by(Alarm.created_at.desc(),Alarm.id.desc()).limit(limit).offset(offset))]


@router.get('/alarms/{alarm_id}',response_model=AlarmResponse)
def detail(alarm_id:ID,user:Reader,db:DB):
    row=db.get(Alarm,alarm_id)
    if row is None: raise APIError(404,'ALARM_NOT_FOUND','告警不存在')
    return public_alarm(row)


def register_action(action):
    def perform(alarm_id:ID,data:AlarmAction,user:Writer,db:DB):
        return public_alarm(transition_alarm(db,alarm_id,action,data))
    perform.__name__='alarm_'+action
    router.add_api_route('/alarms/{alarm_id}/'+action,perform,methods=['POST'],response_model=AlarmResponse)


for action in ['acknowledge','resolve','close']: register_action(action)


@router.post('/device-ingest/{device_code}/alarms',response_model=AlarmResponse)
def report(data:AlarmReport,device:IngestDevice,db:DB):
    return public_alarm(report_alarm(db,device,data))


@router.get('/operation-logs',response_model=list[LogResponse])
def logs(admin:Admin,db:DB,limit:PageSize=50,offset:Offset=0,actor_type:Literal['web','device','system']|None=None,
         actor_id:FilterID|None=None,resource_type:FilterText|None=None,resource_id:FilterID|None=None,action:FilterText|None=None,
         start_time:datetime|None=None,end_time:datetime|None=None):
    validate_time_range(start_time,end_time);query=select(OperationLog)
    for name,value in [('actor_type',actor_type),('actor_id',actor_id),('resource_type',resource_type),('resource_id',resource_id),('action',action)]:
        if value is not None: query=query.where(getattr(OperationLog,name)==value)
    if start_time: query=query.where(OperationLog.created_at>=start_time)
    if end_time: query=query.where(OperationLog.created_at<=end_time)
    return [public_log(row) for row in db.scalars(query.order_by(OperationLog.created_at.desc(),OperationLog.id.desc()).limit(limit).offset(offset))]


@router.get('/triangle-tasks/{task_id}/history',response_model=list[TaskHistoryResponse])
def triangle_history(task_id:ID,user:Reader,db:DB,limit:PageSize=50,offset:Offset=0):
    get_task(db,task_id)
    return task_history(db,task_id,limit,offset)


@router.get('/events/{event_id}/timeline',response_model=list[TimelineResponse])
def event_timeline(event_id:ID,user:Reader,db:DB,limit:PageSize=50,offset:Offset=0):
    get_event(db,event_id)
    return timeline(db,event_id,limit,offset)
