"""App binding endpoints reuse existing accounts, credentials and task resources."""
from typing import Literal
from fastapi import APIRouter, Response
from app.api.dependencies import Admin, DB, IngestDevice, Reader
from app.api.routes import ID, Offset, PageSize, add_device
from app.core.errors import APIError
from app.core.security import TOKEN_TTL_SECONDS, create_access_token
from app.models import Device, DeviceStatus, User
from app.realtime.hub import hub
from app.schemas.bindings import AdminBindingChange, BindDevice, BindingRead, BindResult, DeviceIdentification, DeviceIdentificationRead, MyDeviceRead, RegisteredDeviceCreate, RegisteredDeviceRead
from app.services.authentication import authenticate_user
from app.services.bindings import active_binding, assign_binding, bind_device, identify_device, list_bindings, public_binding, unbind_device
from app.services.serializers import public_device, public_status
from app.services.audit import record

router = APIRouter(prefix='/api/v1', tags=['device-bindings'])


@router.get('/device-bindings', response_model=list[BindingRead])
def binding_list(user: Admin, db: DB, response: Response, limit: PageSize = 50,
                 offset: Offset = 0, binding_status: Literal['active', 'inactive'] | None = None):
    response.headers['Cache-Control'] = 'no-store'
    return list_bindings(db, limit, offset, binding_status)


@router.put('/device-bindings', response_model=BindingRead)
def binding_assign(data: AdminBindingChange, user: Admin, db: DB, response: Response):
    binding, owner, device, affected_users = assign_binding(db, data, user)
    for user_id in affected_users:
        hub.close_user(user_id)
    response.headers['Cache-Control'] = 'no-store'
    return public_binding(binding, owner, device)


@router.post('/devices/register', status_code=201, response_model=RegisteredDeviceRead)
def register_device(data: RegisteredDeviceCreate, user: Admin, db: DB):
    return add_device(data, user, db)


@router.post('/device-ingest/{device_code}/identify', response_model=DeviceIdentificationRead)
def identify(data: DeviceIdentification, device: IngestDevice, db: DB, response: Response):
    identify_device(device, data)
    record(db, 'identified', 'device', device.id)
    db.commit()
    response.headers['Cache-Control'] = 'no-store'
    return {'device': public_device(device), 'binding_code_registered': True}


@router.post('/device-bindings/bind', status_code=201, response_model=BindResult)
def bind(data: BindDevice, db: DB, response: Response):
    user = authenticate_user(db, data.username, data.password)
    try:
        token = create_access_token(user.id, client_type='app')
    except ValueError:
        raise APIError(503, 'AUTH_NOT_CONFIGURED', '认证服务配置未完成') from None
    binding, device = bind_device(db, user, data)
    # Invalidate any pre-binding global connection before accepting new scoped sockets.
    hub.close_user(user.id)
    response.headers['Cache-Control'] = 'no-store'
    return {**public_binding(binding, user, device), 'access_token': token,
            'token_type': 'bearer', 'expires_in': TOKEN_TTL_SECONDS}


@router.get('/my-device', response_model=MyDeviceRead)
def my_device(user: Reader, db: DB, response: Response):
    binding = active_binding(db, user.id)
    device = db.get(Device, binding.device_id)
    status = db.get(DeviceStatus, device.id)
    response.headers['Cache-Control'] = 'no-store'
    return {'binding_id': binding.id, 'binding_status': binding.binding_status,
            'device_id': device.id, 'device_code': device.device_code, 'device_type': device.device_type,
            'enabled': device.enabled, 'online_status': status.online_status if status else 'unknown',
            'battery': status.battery if status else None, 'work_status': status.work_status if status else 'unknown',
            'status': public_status(db, status) if status else None}


@router.delete('/device-bindings/{binding_id}', response_model=BindingRead)
def unbind(binding_id: ID, user: Reader, db: DB, response: Response):
    binding = unbind_device(db, binding_id, user)
    hub.close_user(binding.user_id)
    response.headers['Cache-Control'] = 'no-store'
    return public_binding(binding, db.get(User, binding.user_id), db.get(Device, binding.device_id))
