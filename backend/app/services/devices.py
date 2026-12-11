from datetime import datetime, timedelta, timezone

from geoalchemy2 import WKTElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.models import Device, DevicePosition, DeviceStatus
from app.schemas.api import PositionReport, StatusReport
from app.services.alarms import evaluate_device
from app.services.bindings import identify_device, IDENTITY_FIELDS


def get_device(db: Session, device_id: int, lock=False) -> Device:
    query = select(Device).where(Device.id == device_id)
    if lock:
        query = query.with_for_update()
    device = db.scalar(query)
    if device is None:
        raise APIError(404, "DEVICE_NOT_FOUND", "设备不存在")
    return device


def status_row(db: Session, device: Device) -> DeviceStatus:
    # Callers already lock the Device, serializing first status-row creation.
    status = db.get(DeviceStatus, device.id)
    if status is None:
        status = DeviceStatus(device_id=device.id)
        db.add(status)
    return status


def report_status(db: Session, device: Device, data: StatusReport) -> DeviceStatus:
    identify_device(device, data)
    status = status_row(db, device)
    for key, value in data.model_dump(exclude_unset=True, exclude=IDENTITY_FIELDS).items():
        setattr(status, key, value)
    status.online_status = "online"
    status.last_heartbeat_at = datetime.now(timezone.utc)
    db.flush()
    evaluate_device(db,device,status)
    db.commit()
    db.refresh(status)
    return status


def report_position(db: Session, device: Device, data: PositionReport) -> tuple[DevicePosition, DeviceStatus, bool]:
    identify_device(device, data)
    position, status, update_current = persist_position(db, device, data)
    status.online_status = "online"
    status.last_heartbeat_at = position.received_at
    # Historical point and current state share a single transaction.
    db.flush()
    evaluate_device(db,device,status)
    db.commit()
    db.refresh(position)
    db.refresh(status)
    return position, status, update_current


def persist_position(db: Session, device: Device, data: PositionReport) -> tuple[DevicePosition, DeviceStatus, bool]:
    """Caller holds the Device lock and owns heartbeat, audit and commit policy."""
    now = datetime.now(timezone.utc)
    recorded = data.recorded_at.astimezone(timezone.utc)
    if recorded > now + timedelta(minutes=5):
        raise APIError(422, "FUTURE_POSITION_TIME", "位置采集时间超出允许的时钟偏差")
    point = WKTElement(f"POINT({data.longitude} {data.latitude})", srid=4326)
    position = DevicePosition(device_id=device.id, position=point, speed=data.speed, heading=data.heading, position_accuracy=data.position_accuracy, recorded_at=recorded, received_at=now)
    db.add(position)
    status = status_row(db, device)
    update_current = status.position_recorded_at is None or recorded > status.position_recorded_at
    if update_current:
        status.current_position = point
        status.position_recorded_at = recorded
        status.speed, status.heading, status.position_accuracy = data.speed, data.heading, data.position_accuracy
    return position, status, update_current
