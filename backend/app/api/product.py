"""Read-only operational evidence for the Web; never infers field acceptance."""
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Path, Response
from sqlalchemy import case, func, select

from app.api.dependencies import Admin, DB, Reader
from app.core.errors import APIError
from app.models import AppRecord, Device, DeviceBinding, Event, GatewayCommand, GatewayDevice, GatewayMedia
from app.services import gateway
from app.services.events import get_event

router = APIRouter(prefix='/api/v1', tags=['operational-evidence'])
ID = Annotated[int, Path(gt=0, le=9223372036854775807)]


@router.get('/gateway/overview')
def overview(admin: Admin, db: DB):
    now = gateway.utc()
    start = now - timedelta(days=30)
    supported = select(Device.id).where(Device.enabled.is_(True), Device.device_type != 'slave_cone')
    count = lambda model, *conditions: db.scalar(select(func.count()).select_from(model).where(*conditions))
    command_status = case(((GatewayCommand.status == 'queued') & (GatewayCommand.expires_at <= now), 'expired'), else_=GatewayCommand.status)
    commands = dict(db.execute(select(command_status, func.count()).where(
        GatewayCommand.action == 'deploy', GatewayCommand.created_at >= start,
        GatewayCommand.created_at <= now).group_by(command_status)).all())
    records = dict(db.execute(select(AppRecord.kind, func.count()).where(
        AppRecord.created_at >= start, AppRecord.created_at <= now).group_by(AppRecord.kind)).all())
    evidence_events = select(AppRecord.event_id).where(AppRecord.media_id.is_not(None))
    event_counts = dict(db.execute(select(Event.event_status, func.count()).where(
        Event.id.in_(evidence_events), Event.created_at >= start, Event.created_at <= now,
        Event.event_status != 'invalid').group_by(Event.event_status)).all())
    return {
        'as_of': now, 'window_start': start,
        'devices': {
            'enabled': count(Device, Device.id.in_(supported)),
            'contacted': count(GatewayDevice, GatewayDevice.device_id.in_(supported), GatewayDevice.last_seen_at.is_not(None)),
            'online': count(GatewayDevice, GatewayDevice.device_id.in_(supported), GatewayDevice.server_session == gateway.SERVER_SESSION,
                            GatewayDevice.last_seen_at >= now - timedelta(seconds=8), GatewayDevice.last_seen_at <= now),
            'bound': db.scalar(select(func.count(func.distinct(DeviceBinding.device_id))).where(
                DeviceBinding.device_id.in_(supported), DeviceBinding.binding_status == 'active')),
        },
        'routes': {'total': sum(commands.values()), 'by_status': commands},
        'app_records': {kind: records.get(kind, 0) for kind in ('task', 'snapshot', 'feedback')},
        'evidence_events': {'total': sum(event_counts.values()), 'by_status': event_counts},
    }


@router.get('/events/{event_id}/evidence')
def event_evidence(event_id: ID, user: Reader, db: DB):
    get_event(db, event_id)
    rows = db.execute(select(AppRecord, Device.device_code, GatewayMedia.sha256).join(
        Device, Device.id == AppRecord.device_id).join(GatewayMedia, GatewayMedia.id == AppRecord.media_id).where(
        AppRecord.event_id == event_id).order_by(AppRecord.created_at.desc(), AppRecord.id.desc()).limit(50)).all()
    total = db.scalar(select(func.count()).select_from(AppRecord).where(
        AppRecord.event_id == event_id, AppRecord.media_id.is_not(None)))
    return {'total': total, 'items': [
        {'record_id': record.id, 'device_code': code, 'received_at': record.created_at,
         'sha256': digest, 'image_url': f'/api/v1/events/{event_id}/evidence/{record.id}.jpg'}
        for record, code, digest in rows]}


@router.get('/events/{event_id}/evidence/{record_id}.jpg')
def event_evidence_image(event_id: ID, record_id: ID, user: Reader, db: DB):
    get_event(db, event_id)
    media = db.scalar(select(GatewayMedia).join(AppRecord, AppRecord.media_id == GatewayMedia.id).where(
        AppRecord.id == record_id, AppRecord.event_id == event_id))
    if media is None:
        raise APIError(404, 'EVIDENCE_NOT_FOUND', '该事件没有此图片证据')
    return Response(media.content, media_type='image/jpeg', headers={
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})
