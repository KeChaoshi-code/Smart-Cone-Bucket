"""Business management and local-result synchronization, never motor control."""
from typing import Annotated
from datetime import datetime
import json
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.dependencies import Credentials, DB, IngestDevice, Reader, Writer, current_user, device_bearer, web_subject
from app.api.routes import ID, Offset, PageSize, validate_time_range
from app.core.errors import APIError
from app.core.security import verify_device_token
from app.models import ConeOperation, ConeOperationDevice, ConeOperationHistory, Device, DevicePosition
from app.realtime.hub import hub
from app.schemas.cones import ConeAction, ConeAssignment, ConeConfirmation, ConeCreate, ConePatch, ConeStatus
from app.services.cone_rules import ACTIVE
from app.services.cones import assign_device, confirm_local_result, create_operation, lock_device, lock_operation, master_track_query, patch_operation, public_operation, public_operations, remove_device, sync_status, transition_operation
from app.services.audit import set_actor
from app.services.app_access import app_scoped, bound_device_id, own_cone
from app.services.notifications import notify_bound

router=APIRouter(prefix='/api/v1',tags=['cone-operations'])


def validate_cone_token(db,device,token):
    if device is None: raise APIError(404,'DEVICE_NOT_FOUND','设备不存在')
    if not verify_device_token(token,device.device_token_hash): raise APIError(401,'INVALID_DEVICE_TOKEN','设备凭证无效')
    if not device.enabled: raise APIError(403,'DEVICE_DISABLED','设备已停用')


def sync_identity(device_code:str,data:ConeStatus,token:Annotated[str,Depends(device_bearer)],db:DB):
    device=db.scalar(select(Device).where(Device.device_code==device_code))
    validate_cone_token(db,device,token)
    lock_operation(db,data.operation_id)
    device=lock_device(db,device.id); validate_cone_token(db,device,token)
    set_actor(db,'device',device.id)
    return device,data


def confirmation_actor(operation_id:ID,device_id:ID,credentials:Credentials,db:DB):
    if credentials is None: raise APIError(401,'AUTH_REQUIRED','同步本地确认需要 App 用户或本设备凭证')
    if credentials.credentials.startswith('rip_device_'):
        token=device_bearer(credentials); device=db.get(Device,device_id)
        validate_cone_token(db,device,token)
        lock_operation(db,operation_id); device=lock_device(db,device_id)
        validate_cone_token(db,device,token)
        return 'device',device.id
    user=current_user(web_subject(credentials),db,credentials=credentials)
    if user.role not in {'admin','operator'}: raise APIError(403,'FORBIDDEN','无本地结果同步权限')
    if app_scoped(db):
        bound_device_id(db, lock=True, expected_type='master_cone')
        own_cone(db, operation_id)
    return 'web',user.id


LocalActor=Annotated[tuple,Depends(confirmation_actor)]
SyncContext=Annotated[tuple,Depends(sync_identity)]


def publish(db,operation_id,kind='cone_operation_updated',changed=True):
    value=public_operation(db,operation_id)
    if changed:
        hub.publish(kind,{'cone_operation':value})
        notify_bound(db, kind, {'cone_operation':value}, operation_id=operation_id)
    return value


@router.get('/cone-operations')
def operations(user:Reader,db:DB,limit:PageSize=50,offset:Offset=0):
    query=select(ConeOperation.id)
    if app_scoped(db): query=query.where(ConeOperation.master_device_id==bound_device_id(db))
    ids=db.scalars(query.order_by(ConeOperation.created_at.desc(),ConeOperation.id.desc()).limit(limit).offset(offset))
    return public_operations(db,ids)


@router.post('/cone-operations',status_code=201)
def create(data:ConeCreate,user:Writer,db:DB):
    device_id=bound_device_id(db,lock=True,expected_type='master_cone')
    if device_id is not None:
        if data.master_device_id is not None and data.master_device_id!=device_id:
            raise APIError(403,'DEVICE_NOT_BOUND_TO_USER','不能为其他主锥桶创建作业')
        data=data.model_copy(update={'master_device_id':device_id})
    elif data.master_device_id is None:
        raise APIError(422,'DEVICE_ID_REQUIRED','Web 管理创建作业需要选择主锥桶')
    return publish(db,create_operation(db,data,('web',user.id)).id,'cone_operation_created')


@router.get('/cone-operations/{operation_id}')
def detail(operation_id:ID,user:Reader,db:DB):
    return public_operation(db,operation_id)


@router.patch('/cone-operations/{operation_id}')
def update(operation_id:ID,data:ConePatch,user:Writer,db:DB):
    return publish(db,patch_operation(db,operation_id,data,('web',user.id)).id)


def register_action(action):
    def perform(operation_id:ID,data:ConeAction,user:Writer,db:DB):
        return publish(db,transition_operation(db,operation_id,action,data,('web',user.id)).id)
    perform.__name__='cone_'+action.replace('-','_')
    router.add_api_route('/cone-operations/{operation_id}/'+action,perform,methods=['POST'],name=perform.__name__)


for action in ['start-grouping','mark-ready','start','start-return','complete','abort','pause','resume','fail']:
    register_action(action)


@router.post('/cone-operations/{operation_id}/devices')
def assign(operation_id:ID,data:ConeAssignment,user:Writer,db:DB):
    if app_scoped(db) and data.role=='master' and data.device_id!=bound_device_id(db):
        raise APIError(403,'DEVICE_NOT_BOUND_TO_USER','不能将其他主锥桶编入自己的作业')
    return publish(db,assign_device(db,operation_id,data,('web',user.id)).id)


@router.delete('/cone-operations/{operation_id}/devices/{device_id}')
def detach(operation_id:ID,device_id:ID,data:ConeAction,user:Writer,db:DB):
    return publish(db,remove_device(db,operation_id,device_id,data,('web',user.id)).id)


@router.post('/cone-operations/{operation_id}/devices/{device_id}/park-confirmation')
def park(operation_id:ID,device_id:ID,data:ConeConfirmation,actor:LocalActor,db:DB):
    operation,changed=confirm_local_result(db,operation_id,device_id,'park-confirmed',data,actor)
    return publish(db,operation.id,changed=changed)


@router.post('/cone-operations/{operation_id}/devices/{device_id}/rejoin-confirmation')
def rejoin(operation_id:ID,device_id:ID,data:ConeConfirmation,actor:LocalActor,db:DB):
    operation,changed=confirm_local_result(db,operation_id,device_id,'rejoin-confirmed',data,actor)
    return publish(db,operation.id,changed=changed)


@router.post('/device-ingest/{device_code}/cone-operation-status')
def report(context:SyncContext,db:DB):
    device,data=context
    operation,changed=sync_status(db,data,device)
    return publish(db,operation.id,changed=changed)


@router.get('/device-ingest/{device_code}/cone-operations')
def own_operations(device:IngestDevice,db:DB,limit:PageSize=50,offset:Offset=0,active_only:bool=False):
    query=select(ConeOperation.id).join(ConeOperationDevice,ConeOperationDevice.operation_id==ConeOperation.id).where(ConeOperationDevice.device_id==device.id)
    if active_only: query=query.where(ConeOperation.operation_status.in_(ACTIVE))
    return public_operations(db,db.scalars(query.order_by(ConeOperation.id.desc()).limit(limit).offset(offset)))


@router.get('/cone-operations/{operation_id}/master-track')
def master_track(operation_id:ID,user:Reader,db:DB,start_time:datetime|None=None,end_time:datetime|None=None,limit:Annotated[int,Query(ge=1,le=1000)]=1000):
    validate_time_range(start_time,end_time)
    operation=db.get(ConeOperation,operation_id)
    if operation is None: raise APIError(404,'CONE_OPERATION_NOT_FOUND','锥桶作业不存在')
    query=master_track_query(operation,start_time,end_time)
    query=query.with_only_columns(DevicePosition,func.ST_AsGeoJSON(DevicePosition.position))
    values=list(db.execute(query.order_by(DevicePosition.recorded_at.desc(),DevicePosition.id.desc()).limit(limit)))
    result=[]
    for row,position in reversed(values):
        item={field:getattr(row,field) for field in ['id','device_id','speed','heading','position_accuracy','recorded_at','received_at']}
        item['position']=json.loads(position); result.append(item)
    return result


@router.get('/cone-operations/{operation_id}/history')
def history(operation_id:ID,user:Reader,db:DB,limit:PageSize=50,offset:Offset=0):
    if db.get(ConeOperation,operation_id) is None: raise APIError(404,'CONE_OPERATION_NOT_FOUND','锥桶作业不存在')
    rows=db.scalars(select(ConeOperationHistory).where(ConeOperationHistory.operation_id==operation_id).order_by(ConeOperationHistory.created_at,ConeOperationHistory.id).limit(limit).offset(offset))
    result=[]
    for row in rows:
        item={field:getattr(row,field) for field in ['id','operation_id','device_id','actor_type','actor_id','action','old_status','new_status','confirmation_id','created_at']}
        item['details']={key:value for key,value in row.details.items() if key!='fingerprint'}
        result.append(item)
    return result
