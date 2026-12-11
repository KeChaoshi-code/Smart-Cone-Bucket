"""Phase 3 API tests on migrated, explicitly selected PostGIS test DB.

An outer transaction rolls back every fixture; route commits use savepoints.
"""

from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
import secrets
import sys
from threading import Lock
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" if (ROOT / "backend").is_dir() else ROOT))
try:
    for dependency in ["SQLAlchemy", "GeoAlchemy2", "psycopg", "fastapi", "httpx", "PyJWT"]:
        version(dependency)
except PackageNotFoundError:
    raise unittest.SkipTest("Phase 3 API test dependencies not installed") from None

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.db.session import get_db
from app.main import app
from app.models import Device, EventHistory, User


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL absent; actual API/PostGIS chain not tested")
class APITests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {"SECRET_KEY": secrets.token_hex(32)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.engine = create_engine(os.environ["TEST_DATABASE_URL"], hide_parameters=True, connect_args={"connect_timeout": 5})
        self.addCleanup(self.engine.dispose)
        self.connection = self.engine.connect()
        self.addCleanup(self.connection.close)
        self.transaction = self.connection.begin()
        self.addCleanup(self.transaction.rollback)
        self.assertEqual(self.connection.scalar(text("SELECT version_num FROM alembic_version")), "0012_binding_secret")
        self.password = secrets.token_urlsafe(24)
        self.suffix = secrets.token_hex(8)
        with Session(bind=self.connection, join_transaction_mode="create_savepoint") as session:
            for role in ["admin", "operator", "viewer"]:
                session.add(User(username=f"{role}-{self.suffix}", password_hash=hash_password(self.password), role=role))
            session.commit()

        # REST and WS verification run on different worker threads. This fixture
        # has one outer transaction/Connection, unlike the production pool; its
        # savepoint Sessions must never overlap (including context teardown).
        self.database_lock = Lock()

        @contextmanager
        def database_session():
            with self.database_lock:
                with Session(bind=self.connection, expire_on_commit=False, join_transaction_mode="create_savepoint") as session:
                    yield session

        self.database_session = database_session

        def database_override():
            with database_session() as session:
                try:
                    yield session
                except Exception:
                    session.rollback()
                    raise

        original_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = database_override
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(original_overrides)))
        self.client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.headers = {}
        for role in ["admin", "operator", "viewer"]:
            response = self.client.post("/api/v1/auth/login", json={"username": f"{role}-{self.suffix}", "password": self.password})
            self.assertEqual(response.status_code, 200, "Login fixture failed; response withheld")
            self.headers[role] = {"Authorization": "Bearer " + response.json()["access_token"]}

    def create_device(self):
        response = self.client.post("/api/v1/devices", headers=self.headers["admin"], json={"device_code": "Triangle-" + self.suffix, "name": "测试三角牌", "device_type": "triangle"})
        self.assertEqual(response.status_code, 201)
        device = response.json()
        token = self.client.post(f"/api/v1/devices/{device['id']}/token", headers=self.headers["admin"])
        self.assertEqual(token.status_code, 200)
        return device, {"Authorization": "Bearer " + token.json()["device_token"]}

    def test_realtime_database_messages_and_failed_write_silence(self):
        from app.api.realtime import get_ws_verifier, Principal
        from app.core.security import decode_access_token
        from app.realtime.hub import hub
        from app.models import DeviceStatus
        import time

        def verifier(token):
            subject = decode_access_token(token)
            with self.database_session() as db:
                user = db.get(User, subject)
                if user is None or not user.enabled:
                    raise ValueError("Unavailable fixture user")
            return Principal(subject, time.time() + 60)
        app.dependency_overrides[get_ws_verifier] = lambda: verifier
        device, headers = self.create_device()
        base = f"/api/v1/device-ingest/{device['device_code']}"
        with self.client.websocket_connect('/ws/realtime') as socket:
            socket.send_json({'type': 'authenticate', 'token': self.headers['viewer']['Authorization'].split(' ', 1)[1]})
            self.assertEqual(socket.receive_json()['type'], 'ready')
            response = self.client.post(base + '/status', headers=headers, json={'battery': 80, 'work_status': 'deploying'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(socket.receive_json()['type'], 'device_status_updated')
            self.assertEqual(self.connection.scalar(select(DeviceStatus.battery).where(DeviceStatus.device_id == device['id'])), 80)
            point = {'latitude': 39.9, 'longitude': 116.4, 'recorded_at': datetime.now(timezone.utc).isoformat()}
            response = self.client.post(base + '/position', headers=headers, json=point)
            self.assertEqual(response.status_code, 201)
            message = socket.receive_json()
            self.assertEqual(message['type'], 'device_position_updated')
            self.assertEqual(message['data']['position']['id'], response.json()['position']['id'])
            before = hub.sequence
            self.assertEqual(self.client.post(base + '/position', headers=headers, json={**point, 'latitude': 91}).status_code, 422)
            self.assertEqual(hub.sequence, before)
            event = self.client.post('/api/v1/events', headers=self.headers['operator'], json={'event_code': 'Realtime-' + self.suffix, 'event_type': 'other', 'title': '实时测试', 'latitude': 39.9, 'longitude': 116.4})
            self.assertEqual(event.status_code, 201)
            self.assertEqual(socket.receive_json()['type'], 'event_created')
            path = f"/api/v1/events/{event.json()['id']}"
            self.assertEqual(self.client.patch(path, headers=self.headers['operator'], json={'title': '实时更新测试'}).status_code, 200)
            self.assertEqual(socket.receive_json()['type'], 'event_updated')
            self.assertEqual(self.client.post(path + '/activate', headers=self.headers['operator'], json={}).status_code, 200)
            self.assertEqual(socket.receive_json()['type'], 'event_status_changed')
            before = hub.sequence
            self.assertEqual(self.client.post(path + '/close', headers=self.headers['operator'], json={}).status_code, 409)
            self.assertEqual(hub.sequence, before)
            # Wait for a server close frame before TestClient cancels its portal;
            # otherwise teardown can race the active WebSocket's cleanup.
            socket.send_json({'type': 'finish-test'})
            self.assertEqual(socket.receive()['code'], 4400)

    def triangle_fixture(self):
        device, device_headers = self.create_device()
        event = self.client.post('/api/v1/events', headers=self.headers['operator'], json={'event_code': 'TaskEvent-' + self.suffix, 'event_type': 'vehicle_breakdown', 'title': '任务事件独立性测试', 'longitude': 116.4, 'latitude': 39.9})
        self.assertEqual(event.status_code, 201)
        event = event.json()
        self.assertEqual(self.client.post(f"/api/v1/events/{event['id']}/activate", headers=self.headers['operator'], json={}).status_code, 200)
        payload = {'task_code': 'Task-' + self.suffix, 'device_id': device['id'], 'event_id': event['id'], 'road_scene': 'vehicle_breakdown', 'traffic_direction': 'north', 'target_distance_m': 150, 'target_longitude': 116.401, 'target_latitude': 39.9}
        return device, device_headers, event, payload

    def test_triangle_lifecycle_permissions_and_event_independence(self):
        from app.models import TriangleTask, DeviceStatus
        device, headers, event, payload = self.triangle_fixture()
        self.assertEqual(self.client.post('/api/v1/triangle-tasks', headers=self.headers['viewer'], json=payload).status_code, 403)
        response = self.client.post('/api/v1/triangle-tasks', headers=self.headers['operator'], json=payload)
        self.assertEqual(response.status_code, 201)
        task = response.json(); path = f"/api/v1/triangle-tasks/{task['id']}"
        base = f"/api/v1/device-ingest/{device['device_code']}"
        confirm = base + f"/triangle-tasks/{task['id']}/confirm"
        self.assertEqual(self.client.get(path, headers=self.headers['viewer']).status_code, 200)
        self.assertEqual(self.client.get(base + '/triangle-tasks', headers=headers).json()[0]['id'], task['id'])
        self.assertEqual(self.client.post(path + '/start', headers=self.headers['viewer']).status_code, 403)
        self.assertEqual(self.client.post(path + '/start', headers=headers).status_code, 401)
        self.assertEqual(self.client.post(confirm, headers=self.headers['admin'], json={'state':'deploying'}).status_code, 401)
        self.assertEqual(self.client.post(path + '/start', headers=self.headers['operator']).status_code, 409)
        self.assertEqual(self.client.post(base + '/status', headers=headers, json={'battery':10,'work_status':'standby'}).status_code, 200)
        self.assertEqual(self.client.post(path + '/start', headers=self.headers['operator']).status_code, 409)
        self.assertEqual(self.client.post(base + '/status', headers=headers, json={'battery':80,'work_status':'standby'}).status_code, 200)
        with Session(bind=self.connection, join_transaction_mode='create_savepoint') as db:
            db.execute(text('UPDATE device_status SET last_heartbeat_at=:time WHERE device_id=:id'), {'time':datetime.now(timezone.utc)-timedelta(minutes=3), 'id':device['id']})
            db.commit()
        self.assertEqual(self.client.post(path + '/start', headers=self.headers['operator']).status_code, 409)
        self.assertEqual(self.client.post(base + '/status', headers=headers, json={'battery':80,'work_status':'standby'}).status_code, 200)
        for action, state in [('start','checking')]:
            result = self.client.post(path + '/' + action, headers=self.headers['operator'])
            self.assertEqual(result.status_code,200); self.assertEqual(result.json()['task_status'],state)
        self.assertEqual(self.client.post(confirm, headers=headers, json={'state':'completed','actual_longitude':116.4,'actual_latitude':39.9}).status_code,409)
        for state in ['deploying','deployed']:
            data = {'state': state}
            if state == 'deployed': data.update(actual_longitude=116.401,actual_latitude=39.9)
            result = self.client.post(confirm, headers=headers, json=data)
            self.assertEqual(result.status_code,200); self.assertEqual(result.json()['task_status'],state)
        deployed = result.json()
        self.assertAlmostEqual(deployed['position_error_m'],0,places=4)
        self.assertGreater(deployed['event_target_distance_m'],80)
        self.assertLess(deployed['event_target_distance_m'],90)
        self.assertEqual(self.client.post(path + '/request-return', headers=self.headers['operator']).status_code,200)
        self.assertEqual(self.client.post(confirm, headers=headers, json={'state':'returning'}).status_code,200)
        result = self.client.post(confirm, headers=headers, json={'state':'completed','actual_longitude':116.4,'actual_latitude':39.9})
        self.assertEqual(result.status_code,200)
        for name in ['started_at','deployed_at','return_requested_at','returned_at','completed_at']: self.assertIsNotNone(result.json()[name])
        event_now = self.client.get(f"/api/v1/events/{event['id']}", headers=self.headers['viewer']).json()
        self.assertEqual(event_now['event_status'],'active')
        history = self.client.get(f"/api/v1/events/{event['id']}/history", headers=self.headers['viewer']).json()
        self.assertEqual([item['action'] for item in history],['created','activate'])
        self.assertEqual(self.connection.scalar(select(DeviceStatus.work_status).where(DeviceStatus.device_id == device['id'])),'standby')
        row = self.connection.execute(text('SELECT ST_SRID(target_position), ST_SRID(actual_position), ST_X(target_position), ST_X(actual_position) FROM triangle_tasks WHERE id=:id'), {'id':task['id']}).one()
        self.assertEqual(tuple(row),(4326,4326,116.401,116.4))
        self.assertEqual(self.client.post(confirm, headers=headers, json={'state':'returning'}).status_code,409)
        # Terminal task releases occupancy without closing its event.
        again = self.client.post('/api/v1/triangle-tasks', headers=self.headers['operator'], json={**payload,'task_code':'Second-' + self.suffix})
        self.assertEqual(again.status_code,201)

    def test_triangle_device_ownership_active_uniqueness_and_associations(self):
        from sqlalchemy.exc import IntegrityError
        from app.models import TriangleTask
        device, headers, event, payload = self.triangle_fixture()
        task = self.client.post('/api/v1/triangle-tasks', headers=self.headers['operator'], json=payload)
        self.assertEqual(task.status_code,201); task_id=task.json()['id']
        duplicate = self.client.post('/api/v1/triangle-tasks', headers=self.headers['operator'], json={**payload,'task_code':'Duplicate-' + self.suffix})
        self.assertEqual(duplicate.status_code,409)
        other = self.client.post('/api/v1/devices', headers=self.headers['admin'], json={'device_code':'Other-' + self.suffix,'name':'other','device_type':'triangle'}).json()
        other_token = self.client.post(f"/api/v1/devices/{other['id']}/token", headers=self.headers['admin']).json()['device_token']
        other_headers = {'Authorization':'Bearer ' + other_token}
        self.assertEqual(self.client.post(f"/api/v1/device-ingest/{other['device_code']}/triangle-tasks/{task_id}/confirm", headers=other_headers, json={'state':'deploying'}).status_code,403)
        self.assertEqual(self.client.get(f"/api/v1/device-ingest/{other['device_code']}/triangle-tasks", headers=other_headers).json(),[])
        cone = self.client.post('/api/v1/devices', headers=self.headers['admin'], json={'device_code':'Cone-' + self.suffix,'name':'cone','device_type':'master_cone'}).json()
        self.assertEqual(self.client.post('/api/v1/triangle-tasks', headers=self.headers['operator'], json={**payload,'device_id':cone['id']}).status_code,409)
        self.assertEqual(self.client.post('/api/v1/triangle-tasks', headers=self.headers['operator'], json={**payload,'device_id':-1}).status_code,422)
        self.assertEqual(self.client.post('/api/v1/triangle-tasks', headers=self.headers['operator'], json={**payload,'event_id':9223372036854775807}).status_code,404)
        # Physical FK and CHECK enforcement, with rollback to each savepoint.
        with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
            for column, value in [('event_id',-1),('device_id',-1),('task_status','bogus')]:
                with self.assertRaises(IntegrityError):
                    with db.begin_nested():
                        db.execute(text(f'UPDATE triangle_tasks SET {column}=:value WHERE id=:id'), {'value':value,'id':task_id})
            self.assertEqual(db.scalar(text('SELECT 1')),1)
        self.assertEqual(self.client.post(f'/api/v1/triangle-tasks/{task_id}/abort', headers=self.headers['operator']).status_code,200)
        self.assertEqual(self.client.post(f"/api/v1/events/{event['id']}/invalidate", headers=self.headers['operator'], json={}).status_code,200)
        self.assertEqual(self.client.post('/api/v1/triangle-tasks', headers=self.headers['operator'], json={**payload,'task_code':'Closed-' + self.suffix}).status_code,409)

    def test_triangle_confirmation_retry_revision_and_no_duplicate_broadcast(self):
        from app.realtime.hub import hub
        device, headers, event, payload = self.triangle_fixture()
        self.client.post(f"/api/v1/device-ingest/{device['device_code']}/status",headers=headers,json={'battery':80})
        created=self.client.post('/api/v1/triangle-tasks',headers=self.headers['operator'],json=payload)
        self.assertEqual(created.status_code,201);task=created.json();self.assertEqual(task['revision'],1)
        active_path=f"/api/v1/device-ingest/{device['device_code']}/triangle-tasks?active_only=true"
        self.assertEqual(len(self.client.get(active_path,headers=headers).json()),1)
        path=f"/api/v1/triangle-tasks/{task['id']}"
        confirm=f"/api/v1/device-ingest/{device['device_code']}/triangle-tasks/{task['id']}/confirm"
        start=self.client.post(path+'/start',headers=self.headers['operator'])
        self.assertEqual(start.status_code,200);self.assertEqual(start.json()['revision'],2)
        before=hub.sequence
        self.assertEqual(self.client.post(confirm,headers=headers,json={'state':'deploying','expected_revision':1}).status_code,409)
        self.assertEqual(hub.sequence,before)
        data={'state':'deploying','expected_revision':2}
        first=self.client.post(confirm,headers=headers,json=data)
        self.assertEqual(first.status_code,200);self.assertEqual(first.json()['revision'],3)
        before=hub.sequence
        repeat=self.client.post(confirm,headers=headers,json=data)
        self.assertEqual(repeat.status_code,200);self.assertEqual(repeat.json()['revision'],3);self.assertEqual(hub.sequence,before)
        deployed={'state':'deployed','expected_revision':3,'actual_longitude':116.401,'actual_latitude':39.9}
        self.assertEqual(self.client.post(confirm,headers=headers,json=deployed).status_code,200)
        before=hub.sequence
        self.assertEqual(self.client.post(confirm,headers=headers,json=deployed).status_code,200)
        self.assertEqual(hub.sequence,before)
        self.assertEqual(self.client.post(confirm,headers=headers,json={**deployed,'actual_longitude':116.402}).status_code,409)
        self.client.post(path+'/request-return',headers=self.headers['operator'])
        self.client.post(confirm,headers=headers,json={'state':'returning','expected_revision':5})
        completed={'state':'completed','expected_revision':6,'actual_longitude':116.4,'actual_latitude':39.9}
        self.assertEqual(self.client.post(confirm,headers=headers,json=completed).status_code,200)
        before=hub.sequence
        self.assertEqual(self.client.post(confirm,headers=headers,json=completed).status_code,200)
        self.assertEqual(hub.sequence,before)
        self.assertEqual(self.client.get(active_path,headers=headers).json(),[])
        self.assertEqual(self.client.get(f"/api/v1/events/{event['id']}",headers=self.headers['viewer']).json()['event_status'],'active')

    def test_triangle_list_query_batching_and_seed_cleanup_preserves_unowned_task(self):
        from sqlalchemy import event as sql_event
        from app.models import TriangleTask, Event, DeviceStatus, DevicePosition
        from geoalchemy2 import WKTElement
        import importlib.util
        device, headers, event, payload=self.triangle_fixture()
        created=self.client.post('/api/v1/triangle-tasks',headers=self.headers['operator'],json=payload)
        self.assertEqual(created.status_code,201)
        self.client.post(f"/api/v1/triangle-tasks/{created.json()['id']}/abort",headers=self.headers['operator'])
        second=self.client.post('/api/v1/triangle-tasks',headers=self.headers['operator'],json={**payload,'task_code':'Another-'+self.suffix})
        self.assertEqual(second.status_code,201)
        statements=[]
        def capture(conn,cursor,statement,parameters,context,executemany):
            if statement.lstrip().upper().startswith('SELECT') and 'triangle_tasks' in statement: statements.append(statement)
        sql_event.listen(self.connection,'before_cursor_execute',capture)
        try:
            response=self.client.get('/api/v1/triangle-tasks',headers=self.headers['viewer'])
            self.assertEqual(response.status_code,200)
            self.assertEqual(len(statements),1)
        finally: sql_event.remove(self.connection,'before_cursor_execute',capture)
        spec=importlib.util.spec_from_file_location('review_seed',ROOT/'scripts/seed_phase4.py')
        seed=importlib.util.module_from_spec(spec);spec.loader.exec_module(seed)
        with patch.object(seed,'PREFIX',device['device_code']):
            with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
                with self.assertRaises(seed.SeedConflict):seed.clear_demo(db)
                self.assertIsNotNone(db.get(Device,device['id']))
                # Both tasks belong to this test only. Mark explicit namespace
                # ownership before cleanup; the linked event is outside it.
                db.execute(text('UPDATE triangle_tasks SET task_code=:prefix || id::text WHERE device_id=:device'),{'prefix':device['device_code']+'-','device':device['id']})
                db.commit()
            with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
                # Renaming task codes does not grant permission to erase API
                # audit evidence created by device registration/credentials.
                with self.assertRaisesRegex(seed.SeedConflict,'audit logs'):
                    seed.clear_demo(db)
                self.assertIsNotNone(db.get(Device,device['id']))
                self.assertIsNotNone(db.get(TriangleTask,second.json()['id']))

        # Exercise successful cleanup using pristine ORM seed fixtures, which
        # have no API audit/alarms/bindings. The API-created evidence stays intact.
        clean_prefix='seed-clean-'+self.suffix+'-'
        with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
            clean_device=Device(device_code=clean_prefix+'triangle',name='独立seed清理夹具',device_type='triangle')
            db.add(clean_device);db.flush()
            point=WKTElement('POINT(116.4 39.9)',srid=4326)
            db.add(DeviceStatus(device_id=clean_device.id,current_position=point))
            position=DevicePosition(device_id=clean_device.id,position=point,recorded_at=datetime.now(timezone.utc))
            db.add(position)
            clean_task=TriangleTask(task_code='unowned-clean-'+self.suffix,device_id=clean_device.id,event_id=event['id'],
                                   road_scene='vehicle_breakdown',traffic_direction='north',target_distance_m=150,
                                   target_position=WKTElement('POINT(116.401 39.9)',srid=4326))
            db.add(clean_task);db.commit()
            clean_device_id,clean_task_id,position_id=clean_device.id,clean_task.id,position.id
        with patch.object(seed,'PREFIX',clean_prefix):
            with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
                with self.assertRaises(seed.SeedConflict):seed.clear_demo(db)
                self.assertIsNotNone(db.get(Device,clean_device_id))
                db.get(TriangleTask,clean_task_id).task_code=clean_prefix+'owned-task'
                db.commit()
            with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
                seed.clear_demo(db);db.commit()
                self.assertIsNone(db.get(Device,clean_device_id))
                self.assertIsNone(db.get(DeviceStatus,clean_device_id))
                self.assertIsNone(db.get(DevicePosition,position_id))
                self.assertIsNone(db.get(TriangleTask,clean_task_id))
                self.assertIsNotNone(db.get(Event,event['id']))
                self.assertIsNotNone(db.get(Device,device['id']))
                self.assertIsNotNone(db.get(TriangleTask,second.json()['id']))

    def test_triangle_rejection_pause_failure_and_disabled_device(self):
        device, headers, event, payload = self.triangle_fixture()
        base = f"/api/v1/device-ingest/{device['device_code']}"
        self.client.post(base + '/status',headers=headers,json={'battery':80,'work_status':'standby'})
        def new_task(code):
            result=self.client.post('/api/v1/triangle-tasks',headers=self.headers['operator'],json={**payload,'task_code':code + self.suffix})
            self.assertEqual(result.status_code,201)
            path=f"/api/v1/triangle-tasks/{result.json()['id']}"
            self.assertEqual(self.client.post(path+'/start',headers=self.headers['operator']).status_code,200)
            return path,base+f"/triangle-tasks/{result.json()['id']}/confirm"
        path, confirm=new_task('Reject-')
        self.assertEqual(self.client.post(confirm,headers=headers,json={'state':'rejected','failure_reason':'本地自检失败'}).status_code,200)
        path, confirm=new_task('Pause-')
        self.assertEqual(self.client.post(confirm,headers=headers,json={'state':'deploying'}).status_code,200)
        self.assertEqual(self.client.post(confirm,headers=headers,json={'state':'paused','failure_reason':'本地驻车'}).status_code,200)
        self.assertEqual(self.client.post('/api/v1/triangle-tasks',headers=self.headers['operator'],json={**payload,'task_code':'Occupied-'+self.suffix}).status_code,409)
        self.assertEqual(self.client.post(path+'/request-return',headers=self.headers['operator']).status_code,200)
        self.assertEqual(self.client.post(confirm,headers=headers,json={'state':'returning'}).status_code,200)
        self.assertEqual(self.client.post(confirm,headers=headers,json={'state':'failed','failure_reason':'回收失败'}).status_code,200)
        result=self.client.post('/api/v1/triangle-tasks',headers=self.headers['operator'],json={**payload,'task_code':'Disabled-'+self.suffix})
        self.assertEqual(result.status_code,201)
        self.client.patch(f"/api/v1/devices/{device['id']}",headers=self.headers['admin'],json={'enabled':False})
        self.assertEqual(self.client.post(f"/api/v1/triangle-tasks/{result.json()['id']}/start",headers=self.headers['operator']).status_code,409)

    def test_login_permissions_and_redacted_validation(self):
        invalid = self.client.post("/api/v1/auth/login", json={"username": "missing", "password": self.password})
        self.assertEqual(invalid.status_code, 401)
        self.assertNotIn(self.password, invalid.text)
        self.assertEqual(self.client.get("/api/v1/devices").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/devices", headers=self.headers["viewer"]).status_code, 200)
        denied = self.client.post("/api/v1/devices", headers=self.headers["viewer"], json={"device_code": "bad", "name": "bad", "device_type": "triangle"})
        self.assertEqual(denied.status_code, 403)
        validation = self.client.post("/api/v1/auth/login", json={"username": "x", "password": self.password, "unexpected": self.password})
        self.assertEqual(validation.status_code, 422)
        self.assertNotIn(self.password, validation.text)

    def test_status_position_out_of_order_and_tokens(self):
        device, headers = self.create_device()
        base = f"/api/v1/device-ingest/{device['device_code']}"
        self.assertEqual(self.client.post(base + "/status", headers=self.headers["admin"], json={"battery": 90}).status_code, 401)
        status = self.client.post(base + "/status", headers=headers, json={"battery": 90, "work_status": "standby"})
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["online_status"], "online")
        now = datetime.now(timezone.utc) - timedelta(seconds=10)
        point = {"latitude": 39.9, "longitude": 116.4, "speed": 1, "heading": 180, "position_accuracy": 0.5, "recorded_at": now.isoformat()}
        first = self.client.post(base + "/position", headers=headers, json=point)
        self.assertEqual(first.status_code, 201)
        self.assertTrue(first.json()["current_position_updated"])
        old = self.client.post(base + "/position", headers=headers, json={**point, "longitude": 116.3, "recorded_at": (now - timedelta(seconds=10)).isoformat()})
        self.assertEqual(old.status_code, 201)
        self.assertFalse(old.json()["current_position_updated"])
        self.assertEqual(old.json()["current_status"]["current_position"]["coordinates"], [116.4, 39.9])
        self.assertEqual(len(self.client.get(f"/api/v1/devices/{device['id']}/positions", headers=self.headers["viewer"]).json()), 2)
        self.assertEqual(self.client.post(base + "/position", headers=headers, json={**point, "latitude": 91}).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/devices", headers=headers).status_code, 401)
        self.client.post(f"/api/v1/devices/{device['id']}/token", headers=self.headers["admin"])
        self.assertEqual(self.client.post(base + "/status", headers=headers, json={"battery": 90}).status_code, 401)

    def test_duplicate_unknown_and_disabled_device(self):
        device, headers = self.create_device()
        duplicate = self.client.post("/api/v1/devices", headers=self.headers["admin"], json={"device_code": device["device_code"], "name": "duplicate", "device_type": "triangle"})
        self.assertEqual(duplicate.status_code, 409)
        self.assertNotIn("device_token_hash", self.client.get(f"/api/v1/devices/{device['id']}", headers=self.headers["viewer"]).text)
        self.assertEqual(self.client.post("/api/v1/device-ingest/Missing/status", headers=headers, json={"battery": 10}).status_code, 404)
        self.assertEqual(self.client.patch(f"/api/v1/devices/{device['id']}", headers=self.headers["admin"], json={"enabled": False}).status_code, 200)
        self.assertEqual(self.client.post(f"/api/v1/device-ingest/{device['device_code']}/status", headers=headers, json={"battery": 10}).status_code, 401)
        self.assertEqual(self.client.post(f"/api/v1/devices/{device['id']}/token", headers=self.headers["admin"]).status_code, 409)

    def test_bulk_device_status_reads_real_postgis_and_requires_web_identity(self):
        device,headers=self.create_device()
        response=self.client.post(f"/api/v1/device-ingest/{device['device_code']}/position",headers=headers,json={'longitude':106.55,'latitude':29.56,'recorded_at':datetime.now(timezone.utc).isoformat()})
        self.assertEqual(response.status_code,201)
        statuses=[]
        for offset in range(0,100001,200):
            result=self.client.get('/api/v1/device-statuses',headers=self.headers['viewer'],params={'limit':200,'offset':offset})
            self.assertEqual(result.status_code,200)
            statuses.extend(result.json())
            if len(result.json())<200:break
        row=next(item for item in statuses if item['device_id']==device['id'])
        self.assertEqual(row['current_position']['coordinates'],[106.55,29.56])
        self.assertNotIn('device_token_hash',row)
        self.assertEqual(self.client.get('/api/v1/device-statuses',headers=headers).status_code,401)

    def test_event_auto_defaults_and_edit_without_title(self):
        payload={'event_type':'traffic_accident','road_name':'沪渝高速','description':'服务区入口车辆故障','longitude':106.55,'latitude':29.56}
        first=self.client.post('/api/v1/events',headers=self.headers['operator'],json=payload)
        second=self.client.post('/api/v1/events',headers=self.headers['operator'],json=payload)
        self.assertEqual(first.status_code,201);self.assertEqual(second.status_code,201)
        event=first.json();self.assertNotEqual(event['event_code'],second.json()['event_code'])
        self.assertRegex(event['event_code'],r'^EVT-\d{8}-\d{6}-[A-F0-9]{16}$')
        self.assertEqual(event['title'],'交通事故 · 沪渝高速')
        update=self.client.patch(f"/api/v1/events/{event['id']}",headers=self.headers['operator'],json={'event_type':'road_maintenance','road_name':'服务区连接道'})
        self.assertEqual(update.status_code,200);self.assertEqual(update.json()['title'],'道路养护 · 服务区连接道')
        self.assertEqual(update.json()['event_code'],event['event_code'])
        self.assertEqual(update.json()['location'],event['location'])

    def test_event_search_literal_road_and_description_with_status(self):
        road = 'G50%_沪渝高速-' + self.suffix
        identifiers = []
        for number, name in enumerate([road, road.replace('%_', 'XX')]):
            result = self.client.post('/api/v1/events', headers=self.headers['operator'], json={
                'event_code': f'Search-{number}-{self.suffix}', 'event_type':'other',
                'title':'服务区事故', 'road_name':name, 'description':'重庆方向入口',
                'latitude':29.56, 'longitude':106.55})
            self.assertEqual(result.status_code, 201)
            identifiers.append(result.json()['id'])
        query = {'q':road+' 重庆', 'event_status':'pending'}
        result = self.client.get('/api/v1/events', headers=self.headers['viewer'], params=query)
        self.assertEqual(result.status_code, 200)
        self.assertEqual([row['id'] for row in result.json()], identifiers[:1])
        self.assertEqual(self.client.get('/api/v1/events', headers=self.headers['viewer'], params={**query,'event_status':'active'}).json(), [])
        self.assertEqual(self.client.get('/api/v1/events', params=query).status_code, 401)

    def test_event_lifecycle_and_history(self):
        response = self.client.post("/api/v1/events", headers=self.headers["operator"], json={"event_code": "Event-" + self.suffix, "event_type": "vehicle_breakdown", "title": "测试故障", "latitude": 39.91, "longitude": 116.41})
        self.assertEqual(response.status_code, 201)
        event_id = response.json()["id"]
        path = f"/api/v1/events/{event_id}"
        self.assertEqual(self.client.post(path + "/close", headers=self.headers["operator"], json={}).status_code, 409)
        self.assertEqual(self.client.post(path + "/activate", headers=self.headers["viewer"], json={}).status_code, 403)
        for action, expected in [("activate", "active"), ("request-close", "closing"), ("close", "closed")]:
            result = self.client.post(path + "/" + action, headers=self.headers["operator"], json={"description": "test"})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["event_status"], expected)
        self.assertEqual(self.client.patch(path, headers=self.headers["operator"], json={"title": "edit closed"}).status_code, 409)
        history = self.client.get(path + "/history", headers=self.headers["viewer"]).json()
        self.assertEqual([row["action"] for row in history], ["created", "activate", "request-close", "close"])

    def test_invalidate_permissions_history_and_terminal_state(self):
        for initial in ["pending", "active", "closing"]:
            response = self.client.post("/api/v1/events", headers=self.headers["operator"], json={"event_code": f"Invalidate-{initial}-{self.suffix}", "event_type": "other", "title": "作废测试", "latitude": 39.9, "longitude": 116.4})
            self.assertEqual(response.status_code, 201)
            path = f"/api/v1/events/{response.json()['id']}"
            if initial in {"active", "closing"}:
                self.assertEqual(self.client.post(path + "/activate", headers=self.headers["operator"], json={}).status_code, 200)
            if initial == "closing":
                self.assertEqual(self.client.post(path + "/request-close", headers=self.headers["operator"], json={}).status_code, 200)
            self.assertEqual(self.client.post(path + "/invalidate", headers=self.headers["viewer"], json={}).status_code, 403)
            result = self.client.post(path + "/invalidate", headers=self.headers["operator"], json={"description": "误报作废"})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["event_status"], "invalid")
            self.assertIsNotNone(result.json()["closed_at"])
            history = self.client.get(path + "/history", headers=self.headers["viewer"]).json()
            self.assertEqual(history[-1]["action"], "invalidate")
            self.assertEqual(history[-1]["old_status"], initial)
            self.assertEqual(history[-1]["new_status"], "invalid")
            for action in ["activate", "request-close", "close", "invalidate"]:
                self.assertEqual(self.client.post(path + "/" + action, headers=self.headers["operator"], json={}).status_code, 409)
            self.assertEqual(self.client.patch(path, headers=self.headers["operator"], json={"title": "edit invalid"}).status_code, 409)

    def test_device_crud_revocation_and_position_filters(self):
        device, headers = self.create_device()
        path = f"/api/v1/devices/{device['id']}"
        self.assertEqual(self.client.patch(path, headers=self.headers["operator"], json={"name": "forbidden"}).status_code, 403)
        changed = self.client.patch(path, headers=self.headers["admin"], json={"name": "renamed"})
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(self.client.get(path, headers=self.headers["viewer"]).json()["name"], "renamed")
        base = f"/api/v1/device-ingest/{device['device_code']}"
        self.assertEqual(self.client.post(base + "/status", headers={"Authorization": "Bearer rip_device_wrong"}, json={"battery": 10}).status_code, 401)
        now = datetime.now(timezone.utc) - timedelta(seconds=10)
        point = {"latitude": 39.9, "longitude": 116.4, "recorded_at": now.isoformat()}
        self.assertEqual(self.client.post(base + "/position", headers=headers, json=point).status_code, 201)
        filtered = self.client.get(path + "/positions", headers=self.headers["viewer"], params={"start_time": (now - timedelta(seconds=1)).isoformat(), "end_time": (now + timedelta(seconds=1)).isoformat(), "limit": 1})
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(len(filtered.json()), 1)
        self.assertEqual(self.client.get(path + "/positions", headers=self.headers["viewer"], params={"limit": 1001}).status_code, 422)
        self.assertEqual(self.client.get(path + "/positions", headers=self.headers["viewer"], params={"start_time": now.isoformat(), "end_time": (now - timedelta(seconds=1)).isoformat()}).status_code, 400)
        self.assertEqual(self.client.delete(path + "/token", headers=self.headers["viewer"]).status_code, 403)
        self.assertEqual(self.client.delete(path + "/token", headers=self.headers["admin"]).status_code, 204)
        self.assertEqual(self.client.post(base + "/status", headers=headers, json={"battery": 10}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
