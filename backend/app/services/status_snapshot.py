"""One read query per status page, including PostGIS conversion in the SELECT."""
import json
from sqlalchemy import func, select
from app.models import Device, DeviceStatus
from app.services.serializers import STATUS_FIELDS


def status_snapshot_query(limit: int, offset: int):
    return select(*(getattr(DeviceStatus, name) for name in STATUS_FIELDS),
                  func.ST_AsGeoJSON(DeviceStatus.current_position).label('current_position')).join(
                      Device, Device.id == DeviceStatus.device_id).order_by(DeviceStatus.device_id).limit(limit).offset(offset)


def status_snapshot(db, limit: int, offset: int):
    result = []
    from app.services.app_access import app_scoped, device_scope
    query = status_snapshot_query(limit, offset)
    if app_scoped(db): query = query.where(DeviceStatus.device_id.in_(device_scope(db)))
    for row in db.execute(query).mappings():
        value = dict(row)
        point = value['current_position']
        value['current_position'] = json.loads(point) if point else None
        result.append(value)
    return result
