from datetime import datetime, timezone

from geoalchemy2 import WKTElement
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.models import Event, EventHistory
from app.schemas.api import EventCreate, EventPatch
from app.services.event_rules import next_status
from app.services.audit import record
from app.services.event_defaults import event_summary


def event_list_query(event_status: str | None = None, q: str | None = None):
    query = select(Event)
    if event_status:
        query = query.where(Event.event_status == event_status)
    # Parameterized literal matching: % and _ in a road/name are not wildcards.
    for word in (q or "").split():
        query = query.where(or_(*(column.icontains(word, autoescape=True) for column in
                                 (Event.event_code, Event.title, Event.road_name, Event.description, Event.event_type))))
    return query.order_by(Event.created_at.desc(), Event.id.desc())


def get_event(db: Session, event_id: int, lock=False) -> Event:
    query = select(Event).where(Event.id == event_id)
    if lock:
        query = query.with_for_update()
    event = db.scalar(query)
    if event is None:
        raise APIError(404, "EVENT_NOT_FOUND", "事件不存在")
    return event


def create_event(db: Session, data: EventCreate, *, commit=True) -> Event:
    values = data.model_dump(exclude={"latitude", "longitude"})
    values['title'] = data.title or event_summary(data.event_type, data.road_name)
    event = Event(**values, location=WKTElement(f"POINT({data.longitude} {data.latitude})", srid=4326), event_status="pending")
    db.add(event)
    db.flush()
    history=EventHistory(event_id=event.id, action="created", new_status="pending", description="管理端创建事件")
    db.add(history);db.flush()
    record(db,'created','event',event.id,event_id=event.id,details={'new_status':'pending','event_history_id':history.id})
    if commit:
        db.commit()
        db.refresh(event)
    return event


def patch_event(db: Session, event_id: int, data: EventPatch) -> Event:
    event = get_event(db, event_id, lock=True)
    if event.event_status in {"closed", "invalid"}:
        raise APIError(409, "EVENT_TERMINAL", "已结束事件不能修改")
    values = data.model_dump(exclude_unset=True)
    if "latitude" in values:
        event.location = WKTElement(f"POINT({values.pop('longitude')} {values.pop('latitude')})", srid=4326)
    for key, value in values.items():
        setattr(event, key, value)
    if 'title' not in values and {'event_type', 'road_name'} & values.keys():
        event.title = event_summary(event.event_type, event.road_name)
    history=EventHistory(event_id=event.id, action="updated", old_status=event.event_status, new_status=event.event_status, description="管理端修改事件信息")
    db.add(history);db.flush()
    record(db,'updated','event',event.id,event_id=event.id,details={'fields':sorted(data.model_fields_set),'event_history_id':history.id})
    db.commit()
    db.refresh(event)
    return event


def transition_event(db: Session, event_id: int, action: str, description: str | None) -> Event:
    event = get_event(db, event_id, lock=True)
    old = event.event_status
    try:
        target = next_status(old, action)
    except ValueError:
        raise APIError(409, "ILLEGAL_EVENT_TRANSITION", "事件状态不允许此操作") from None
    event.event_status = target
    if target in {"closed", "invalid"}:
        event.closed_at = datetime.now(timezone.utc)
    history=EventHistory(event_id=event.id, action=action, old_status=old, new_status=target, description=description)
    db.add(history);db.flush()
    record(db,action,'event',event.id,event_id=event.id,description=description,details={'old_status':old,'new_status':target,'event_history_id':history.id})
    db.commit()
    db.refresh(event)
    return event
