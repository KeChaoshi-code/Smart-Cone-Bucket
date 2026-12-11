"""Explicit public fields: never serialize ORM objects or credential hashes."""

import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Event, EventHistory
STATUS_FIELDS = ("device_id", "online_status", "work_status", "battery", "position_accuracy", "heading", "speed", "health_status", "warning_state", "position_recorded_at", "last_heartbeat_at", "updated_at")


def point_json(db: Session, point):
    if point is None:
        return None
    binary = bytes.fromhex(point.data) if isinstance(point.data, str) else bytes(point.data)
    return json.loads(db.scalar(select(func.ST_AsGeoJSON(func.ST_GeomFromEWKB(binary)))))


def public_device(device):
    return {name: getattr(device, name) for name in ["id", "device_code", "name", "device_type", "enabled", "created_at", "updated_at"]}


def public_status(db, status):
    result = {name: getattr(status, name) for name in STATUS_FIELDS}
    result["current_position"] = point_json(db, status.current_position)
    return result


def public_position(db, position):
    result = {name: getattr(position, name) for name in ["id", "device_id", "speed", "heading", "position_accuracy", "recorded_at", "received_at"]}
    result["position"] = point_json(db, position.position)
    return result


def public_event(db: Session, event: Event, with_history=False):
    result = {name: getattr(event, name) for name in ["id", "event_code", "event_type", "event_status", "title", "description", "road_name", "road_direction", "lane", "severity", "confidence", "source", "created_at", "updated_at", "expire_at", "closed_at"]}
    result["location"] = point_json(db, event.location)
    result["geometry"] = point_json(db, event.geometry)
    if with_history:
        rows = db.scalars(select(EventHistory).where(EventHistory.event_id == event.id).order_by(EventHistory.created_at.desc(), EventHistory.id.desc()).limit(100)).all()
        result["event_history"] = [{name: getattr(row, name) for name in ["id", "event_id", "action", "old_status", "new_status", "description", "created_at"]} for row in rows]
    return result
