"""Opt-in demo data for an independent migrated PostgreSQL/PostGIS database.

Never uses the project's DATABASE_URL as the seed target. Secrets are entered
with getpass or SEED_DATABASE_URL, never printed. No default user password.
"""
import argparse
from datetime import datetime, timedelta, timezone
from getpass import getpass
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
PREFIX = 'phase4-demo-'
class SeedConflict(ValueError):
    pass

ALLOWED_DATABASES = {'risk_incident_dev', 'risk_incident_test'}


def seed_url(raw):
    from sqlalchemy.engine import make_url
    try:
        url = make_url(raw)
    except Exception:
        raise ValueError('Seed database URL is invalid') from None
    if url.drivername != 'postgresql+psycopg' or url.database not in ALLOWED_DATABASES or url.host != '127.0.0.1':
        raise ValueError('Seed only supports loopback risk_incident_dev or risk_incident_test; risk_incident is forbidden')
    return url


def clear_demo(session):
    from sqlalchemy import delete, select
    from app.models import Device, DevicePosition, DeviceStatus, Event, EventHistory, User, TriangleTask, ConeOperation, ConeOperationDevice, Alarm, OperationLog, DeviceBinding
    from sqlalchemy import or_
    # startswith(autoescape=True) avoids interpreting underscores as LIKE wildcards.
    event_ids = select(Event.id).where(Event.event_code.startswith(PREFIX, autoescape=True))
    device_ids = select(Device.id).where(Device.device_code.startswith(PREFIX, autoescape=True))
    cone_refs = or_(ConeOperation.event_id.in_(event_ids), ConeOperation.master_device_id.in_(device_ids),
                    ConeOperation.id.in_(select(ConeOperationDevice.operation_id).where(ConeOperationDevice.device_id.in_(device_ids))))
    if session.scalar(select(ConeOperation.id).where(cone_refs).limit(1)) is not None:
        raise SeedConflict('Seed cleanup blocked: a cone operation references demo devices/events; no records deleted. Preserve its parking/history evidence.')
    related = or_(TriangleTask.event_id.in_(event_ids), TriangleTask.device_id.in_(device_ids))
    owned = TriangleTask.task_code.startswith(PREFIX, autoescape=True)
    if session.scalar(select(TriangleTask.id).where(related, ~owned).limit(1)) is not None:
        raise SeedConflict('Seed cleanup blocked: a task outside phase4-demo namespace references demo devices/events. Preserve or explicitly remove that task before clearing the seed.')
    if session.scalar(select(Alarm.id).where(or_(Alarm.device_id.in_(device_ids),Alarm.event_id.in_(event_ids))).limit(1)) is not None:
        raise SeedConflict('Seed cleanup blocked: alarms reference demo data; preserve alarm/history evidence. No records deleted.')
    user_ids=select(User.id).where(User.username.startswith(PREFIX,autoescape=True))
    audit_refs=or_(OperationLog.event_id.in_(event_ids),
                  (OperationLog.resource_type=='device') & OperationLog.resource_id.in_(device_ids),
                  (OperationLog.actor_type=='web') & OperationLog.actor_id.in_(user_ids),
                  OperationLog.resource_type.in_(['user','auth']) & OperationLog.resource_id.in_(user_ids))
    if session.scalar(select(OperationLog.id).where(audit_refs).limit(1)) is not None:
        raise SeedConflict('Seed cleanup blocked: audit logs reference demo data; no records deleted.')
    if session.scalar(select(DeviceBinding.id).where(or_(DeviceBinding.device_id.in_(device_ids),DeviceBinding.user_id.in_(user_ids))).limit(1)) is not None:
        raise SeedConflict('Seed cleanup blocked: binding history references demo data; no records deleted.')
    session.execute(delete(TriangleTask).where(related, owned))
    session.execute(delete(EventHistory).where(EventHistory.event_id.in_(event_ids)))
    session.execute(delete(Event).where(Event.id.in_(event_ids)))
    session.execute(delete(DevicePosition).where(DevicePosition.device_id.in_(device_ids)))
    session.execute(delete(DeviceStatus).where(DeviceStatus.device_id.in_(device_ids)))
    session.execute(delete(Device).where(Device.id.in_(device_ids)))
    session.execute(delete(User).where(User.username.startswith(PREFIX, autoescape=True)))


def main():
    parser = argparse.ArgumentParser(description='Independent Phase 4 development seed')
    parser.add_argument('--clear', action='store_true', help='Delete only phase4-demo namespace records')
    parser.add_argument('--migrate', action='store_true', help='Apply existing migrations to the independent database')
    args = parser.parse_args()
    try:
        raw = os.environ.get('SEED_DATABASE_URL')
        if not raw:
            if not sys.stdin.isatty():
                raise ValueError('Set SEED_DATABASE_URL for an independent development database')
            raw = getpass('Independent development database URL (hidden): ')
        url = seed_url(raw)
        if args.migrate:
            from alembic import command
            from alembic.config import Config
            from app.db.session import get_engine
            previous = os.environ.get('DATABASE_URL')
            os.environ['DATABASE_URL'] = url.render_as_string(hide_password=False)
            get_engine.cache_clear()
            try:
                command.upgrade(Config(str(ROOT / 'backend/alembic.ini')), 'head')
            finally:
                get_engine().dispose()
                get_engine.cache_clear()
                if previous is None:
                    os.environ.pop('DATABASE_URL', None)
                else:
                    os.environ['DATABASE_URL'] = previous
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import Session
        from geoalchemy2 import WKTElement
        from app.core.security import hash_password, PASSWORD_MIN_LENGTH
        from app.models import Device, DevicePosition, DeviceStatus, Event, EventHistory, User
        engine = create_engine(url, hide_parameters=True, echo=False, connect_args={'connect_timeout': 5})
        try:
            with Session(engine) as session, session.begin():
                if args.clear:
                    clear_demo(session)
                else:
                    if session.scalar(select(Device.id).where(Device.device_code.startswith(PREFIX, autoescape=True))) is not None or session.scalar(select(Event.id).where(Event.event_code.startswith(PREFIX, autoescape=True))) is not None or session.scalar(select(User.id).where(User.username.startswith(PREFIX, autoescape=True))) is not None:
                        raise ValueError('Demo namespace already exists; use --clear before reseeding')
                    if not sys.stdin.isatty():
                        raise ValueError('Seed user password requires an interactive terminal')
                    password = getpass(f'Password for demo admin/operator/viewer ({PASSWORD_MIN_LENGTH}–1024 characters): ')
                    if not PASSWORD_MIN_LENGTH <= len(password) <= 1024 or password != getpass('Confirm demo password: '):
                        raise ValueError('Password length or confirmation invalid')
                    for role in ['admin', 'operator', 'viewer']:
                        session.add(User(username=PREFIX + role, role=role, password_hash=hash_password(password)))
                    now = datetime.now(timezone.utc)
                    for kind, coordinates, work, battery in [
                        ('triangle', (116.4, 39.9), 'deployed', 82),
                        ('master_cone', (116.404, 39.902), 'working', 74),
                        ('slave_cone', (116.406, 39.903), 'standby', 14),
                    ]:
                        device = Device(device_code=PREFIX + kind, name={'triangle': '演示三角警示牌', 'master_cone': '演示主锥桶', 'slave_cone': '演示从锥桶'}[kind], device_type=kind)
                        session.add(device); session.flush()
                        point = WKTElement(f'POINT({coordinates[0]} {coordinates[1]})', srid=4326)
                        session.add(DeviceStatus(device_id=device.id, online_status='online', work_status=work, battery=battery, health_status='normal', warning_state='battery_low' if kind == 'slave_cone' else 'none', last_heartbeat_at=now, current_position=point, position_recorded_at=now))
                        session.add(DevicePosition(device_id=device.id, position=point, recorded_at=now))
                    for index, (status, kind, title) in enumerate([('active', 'vehicle_breakdown', '演示 · 车辆故障警示'), ('pending', 'road_maintenance', '演示 · 道路养护待确认')]):
                        event = Event(event_code=PREFIX + str(index + 1), title=title, event_type=kind, location=WKTElement(f'POINT({116.401 + index * .004} {39.901 + index * .002})', srid=4326), event_status=status, severity='high' if index == 0 else 'medium', source='phase4-development-seed', created_at=now - timedelta(minutes=index + 2))
                        session.add(event); session.flush()
                        session.add(EventHistory(event_id=event.id, action='created', new_status='pending', description='独立开发 seed'))
                        if status == 'active':
                            session.add(EventHistory(event_id=event.id, action='activate', old_status='pending', new_status='active', description='独立开发 seed 激活'))
        finally:
            engine.dispose()
    except SeedConflict as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        # Do not expose driver details, URLs or interactive passwords.
        raise SystemExit(f'Seed failed ({type(error).__name__}); check isolated database, migration and input. Secrets withheld.') from None
    print('Development demo records cleared.' if args.clear else 'Development seed created: 3 devices, 2 events, 3 users. No credentials printed.')


if __name__ == '__main__':
    main()
