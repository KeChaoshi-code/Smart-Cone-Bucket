from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Path, Query, Request, Response
from sqlalchemy import select

from app.api.dependencies import Admin, DB, IngestDevice, Reader, Writer
from app.core.errors import APIError
from app.core.security import TOKEN_TTL_SECONDS, create_access_token, new_device_token
from app.models import Device, DevicePosition, DeviceStatus, Event, EventHistory, User
from app.schemas.api import DeviceCreate, DevicePatch, EventCreate, EventPatch, EventStatus, Login, PositionReport, StatusReport, Transition, aware_time
from app.services.devices import get_device, report_position, report_status
from app.services.events import create_event, event_list_query, get_event, patch_event, transition_event
from app.services.serializers import public_device, public_event, public_position, public_status

from app.realtime.hub import hub
from app.services.audit import record,set_actor
from app.services.status_snapshot import status_snapshot
from app.schemas.device_status import DeviceStatusRead
from app.services.authentication import authenticate_user
from app.services.app_access import app_scoped, device_scope
from app.services.notifications import notify_bound

router = APIRouter(prefix="/api/v1")
ID = Annotated[int, Path(gt=0, le=9223372036854775807)]
PageSize = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=100000)]


@router.get('/device-statuses', tags=['devices'], response_model=list[DeviceStatusRead])
def list_device_statuses(user: Reader, db: DB, limit: PageSize = 50, offset: Offset = 0):
    return status_snapshot(db, limit, offset)


@router.post("/auth/login", tags=["auth"])
def login(data: Login, db: DB, response: Response, request: Request):
    user = authenticate_user(db, data.username, data.password)
    from app.core.accounts import account_type, require_account_client
    require_account_client(user, data.client_type)
    from app.services.business_trace import trace_user
    trace_user(request, user, data.client_type)
    try:
        token = create_access_token(user.id, client_type=data.client_type)
    except ValueError:
        raise APIError(503, "AUTH_NOT_CONFIGURED", "认证服务配置未完成") from None
    response.headers["Cache-Control"] = "no-store"
    set_actor(db,'web',user.id)
    record(db,'login','auth',user.id)
    if isinstance(getattr(db,'info',None),dict): db.commit()
    return {"access_token": token, "token_type": "bearer", "expires_in": TOKEN_TTL_SECONDS, "user": {"id": user.id, "username": user.username, "role": user.role, "account_type": account_type(user)}}


@router.get("/devices", tags=["devices"])
def list_devices(user: Reader, db: DB, limit: PageSize = 50, offset: Offset = 0):
    query = select(Device)
    if app_scoped(db): query = query.where(Device.id.in_(device_scope(db)))
    return [public_device(d) for d in db.scalars(query.order_by(Device.id).limit(limit).offset(offset))]


@router.post("/devices", status_code=201, tags=["devices"])
def add_device(data: DeviceCreate, user: Admin, db: DB):
    device = Device(**data.model_dump())
    db.add(device)
    db.flush()
    db.add(DeviceStatus(device_id=device.id))
    record(db,'created','device',device.id,details={'device_type':device.device_type})
    db.commit()
    db.refresh(device)
    result = public_device(device)
    hub.publish("device_created", {"device": result})
    return result


@router.get("/devices/{device_id}", tags=["devices"])
def device_detail(device_id: ID, user: Reader, db: DB):
    return public_device(get_device(db, device_id))


@router.patch("/devices/{device_id}", tags=["devices"])
def change_device(device_id: ID, data: DevicePatch, user: Admin, db: DB):
    device = get_device(db, device_id, lock=True)
    for key, value in data.model_dump(exclude_unset=True).items():
        setattr(device, key, value)
    if not device.enabled:
        device.device_token_hash = None
        from app.services.gateway import cancel_binding_control
        cancel_binding_control(db, device.id)
    record(db,'updated','device',device.id,details={'fields':sorted(data.model_fields_set),'enabled':device.enabled})
    db.commit()
    db.refresh(device)
    result = public_device(device)
    hub.publish("device_updated", {"device": result})
    return result


@router.post("/devices/{device_id}/token", tags=["device-credentials"])
def issue_device_token(device_id: ID, user: Admin, db: DB, response: Response):
    device = get_device(db, device_id, lock=True)
    if not device.enabled:
        raise APIError(409, "DEVICE_DISABLED", "停用设备不能签发凭证")
    token, digest = new_device_token()
    device.device_token_hash = digest
    record(db,'credential_issued','device',device.id)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"device_code": device.device_code, "device_token": token}


@router.delete("/devices/{device_id}/token", status_code=204, tags=["device-credentials"])
def revoke_device_token(device_id: ID, user: Admin, db: DB):
    device = get_device(db, device_id, lock=True)
    device.device_token_hash = None
    record(db,'credential_revoked','device',device.id)
    db.commit()
    return Response(status_code=204)


@router.get("/devices/{device_id}/status", tags=["devices"])
def device_status(device_id: ID, user: Reader, db: DB):
    get_device(db, device_id)
    status = db.get(DeviceStatus, device_id)
    if status is None:
        raise APIError(404, "STATUS_NOT_FOUND", "设备尚无状态")
    return public_status(db, status)


@router.post("/device-ingest/{device_code}/status", tags=["device-ingest"])
def ingest_status(data: StatusReport, device: IngestDevice, db: DB):
    result = public_status(db, report_status(db, device, data))
    hub.publish("device_status_updated", {"device": public_device(device), "status": result})
    notify_bound(db, 'device_status_updated', {'device': public_device(device), 'status': result}, device_id=device.id)
    return result


@router.post("/device-ingest/{device_code}/position", status_code=201, tags=["device-ingest"])
def ingest_position(data: PositionReport, device: IngestDevice, db: DB):
    position, status, updated = report_position(db, device, data)
    result = {"position": public_position(db, position), "current_status": public_status(db, status), "current_position_updated": updated}
    hub.publish("device_position_updated", {"device": public_device(device), **result})
    notify_bound(db, 'device_position_updated', {'device': public_device(device), **result}, device_id=device.id)
    return result


def validate_time_range(start_time, end_time):
    try:
        aware_time(start_time)
        aware_time(end_time)
    except ValueError:
        raise APIError(422, "TIMEZONE_REQUIRED", "时间参数必须包含时区") from None
    if start_time and end_time and start_time > end_time:
        raise APIError(400, "INVALID_TIME_RANGE", "开始时间不能晚于结束时间")


@router.get("/devices/{device_id}/positions", tags=["devices"])
def positions(device_id: ID, user: Reader, db: DB, start_time: datetime | None = None, end_time: datetime | None = None, limit: Annotated[int, Query(ge=1, le=1000)] = 100):
    validate_time_range(start_time, end_time)
    get_device(db, device_id)
    query = select(DevicePosition).where(DevicePosition.device_id == device_id)
    if start_time:
        query = query.where(DevicePosition.recorded_at >= start_time)
    if end_time:
        query = query.where(DevicePosition.recorded_at <= end_time)
    query = query.order_by(DevicePosition.recorded_at.desc(), DevicePosition.id.desc()).limit(limit)
    return [public_position(db, p) for p in db.scalars(query)]


@router.get("/events", tags=["events"])
def list_events(user: Reader, db: DB, limit: PageSize = 50, offset: Offset = 0, event_status: EventStatus | None = None,
                q: Annotated[str | None, Query(max_length=120)] = None):
    query = event_list_query(event_status, q).limit(limit).offset(offset)
    return [public_event(db, event) for event in db.scalars(query)]


@router.post("/events", status_code=201, tags=["events"])
def add_event(data: EventCreate, user: Writer, db: DB):
    result = public_event(db, create_event(db, data), with_history=True)
    hub.publish("event_created", {"event": result})
    return result


@router.get("/events/{event_id}", tags=["events"])
def event_detail(event_id: ID, user: Reader, db: DB):
    return public_event(db, get_event(db, event_id), with_history=True)


@router.get("/events/{event_id}/history", tags=["events"])
def event_history(event_id: ID, user: Reader, db: DB, limit: PageSize = 50, offset: Offset = 0):
    get_event(db, event_id)
    rows = db.scalars(select(EventHistory).where(EventHistory.event_id == event_id).order_by(EventHistory.created_at, EventHistory.id).limit(limit).offset(offset))
    return [{key: getattr(row, key) for key in ["id", "event_id", "action", "old_status", "new_status", "description", "created_at"]} for row in rows]


@router.patch("/events/{event_id}", tags=["events"])
def change_event(event_id: ID, data: EventPatch, user: Writer, db: DB):
    result = public_event(db, patch_event(db, event_id, data), with_history=True)
    hub.publish("event_updated", {"event": result})
    return result


@router.post("/events/{event_id}/activate", tags=["events"])
def activate(event_id: ID, data: Transition, user: Writer, db: DB):
    result = public_event(db, transition_event(db, event_id, "activate", data.description), with_history=True)
    hub.publish("event_status_changed", {"event": result})
    return result


@router.post("/events/{event_id}/request-close", tags=["events"])
def request_close(event_id: ID, data: Transition, user: Writer, db: DB):
    result = public_event(db, transition_event(db, event_id, "request-close", data.description), with_history=True)
    hub.publish("event_status_changed", {"event": result})
    return result


@router.post("/events/{event_id}/close", tags=["events"])
def close(event_id: ID, data: Transition, user: Writer, db: DB):
    result = public_event(db, transition_event(db, event_id, "close", data.description), with_history=True)
    hub.publish("event_status_changed", {"event": result})
    return result


@router.post("/events/{event_id}/invalidate", tags=["events"])
def invalidate(event_id: ID, data: Transition, user: Writer, db: DB):
    result = public_event(db, transition_event(db, event_id, "invalidate", data.description), with_history=True)
    hub.publish("event_status_changed", {"event": result})
    return result
