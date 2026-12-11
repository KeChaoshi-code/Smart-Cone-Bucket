"""Resolve authoritative active bindings, then deliver via the existing hub."""
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from app.models import ConeOperation, ConeOperationDevice, DeviceBinding
from app.realtime.hub import hub
from app.services.cone_rules import ACTIVE


def recipients(db, *, device_id=None, operation_id=None):
    masters = select(ConeOperation.master_device_id)
    if operation_id is not None:
        masters = masters.where(ConeOperation.id == operation_id)
    else:
        masters = masters.join(ConeOperationDevice).where(
            ConeOperationDevice.device_id == device_id, ConeOperation.operation_status.in_(ACTIVE))
    query = select(DeviceBinding.user_id, DeviceBinding.id).where(
        DeviceBinding.binding_status == 'active',
        or_(DeviceBinding.device_id == device_id, DeviceBinding.device_id.in_(masters)))
    return list(db.execute(query))


def deliver(kind, value, targets):
    for user_id, binding_id in targets:
        hub.publish_to_user(user_id, kind, value, binding_id=binding_id)


def notify_bound(db, kind, value, *, device_id=None, operation_id=None):
    if isinstance(db, Session):
        deliver(kind, value, recipients(db, device_id=device_id, operation_id=operation_id))
