"""Actual PostGIS transactions for App -> cloud -> firmware -> App/Web."""
import base64
import asyncio
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session
from app.business import app as business
from app.main import app as web
from app.core.security import create_access_token, hash_password, verify_password
from app.db.session import get_db
from app.models import AppRecord, Device, DeviceBinding, DevicePosition, DeviceStatus, Event, GatewayCommand, GatewayDevice, GatewayMedia, GatewayUpload, OperationLog, User
from app.services import gateway
from app.services.business_trace import business_monitor


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'), 'requires explicit native PostGIS test database')
class GatewayIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = secrets.token_urlsafe(16)
        cls.password_hash = hash_password(cls.password)
        cls.binding_hash = hash_password('123456')

    def setUp(self):
        environment = patch.dict(os.environ, {'SECRET_KEY': secrets.token_hex(32)})
        environment.start(); self.addCleanup(environment.stop)
        engine = create_engine(os.environ['TEST_DATABASE_URL'], hide_parameters=True)
        self.addCleanup(engine.dispose)
        connection = engine.connect(); self.addCleanup(connection.close)
        transaction = connection.begin(); self.addCleanup(transaction.rollback)
        self.db = Session(bind=connection, join_transaction_mode='create_savepoint', expire_on_commit=False)
        self.addCleanup(self.db.close)
        suffix = secrets.token_hex(6)
        self.user = User(username='app-' + suffix, password_hash=self.password_hash, role='viewer', enabled=True)
        self.other = User(username='other-' + suffix, password_hash=self.password_hash, role='operator', enabled=True)
        self.admin = User(username='admin-' + suffix, password_hash=self.password_hash, role='admin', enabled=True)
        self.device = Device(device_code='CONE-' + suffix, device_type='master_cone', name='真实协议夹具', binding_code_hash=self.binding_hash, enabled=True)
        self.second = Device(device_code='CONE2-' + suffix, device_type='master_cone', name='隔离设备', binding_code_hash=self.binding_hash, enabled=True)
        self.db.add_all([self.user, self.other, self.admin, self.device, self.second]); self.db.flush()
        self.db.add_all([DeviceStatus(device_id=self.device.id), DeviceStatus(device_id=self.second.id)])
        self.db.commit()
        for application in (business, web):
            old = application.dependency_overrides.copy()
            self.addCleanup(lambda app=application, overrides=old: (app.dependency_overrides.clear(), app.dependency_overrides.update(overrides)))
            def database():
                try:
                    yield self.db
                except Exception:
                    self.db.rollback()
                    raise
            application.dependency_overrides[get_db] = database
        self.client = TestClient(business, raise_server_exceptions=False); self.addCleanup(self.client.close)
        self.web = TestClient(web, raise_server_exceptions=False); self.addCleanup(self.web.close)
        self.web_headers = {'Authorization': 'Bearer ' + create_access_token(self.admin.id)}
        self.headers = self.login(self.user)
        self.other_headers = self.login(self.other)
        self.seq = 0
        self.operator_seq = 0
        self.boot = '1' * 16
        self.addCleanup(gateway.frames.clear, self.device.id)
        self.addCleanup(gateway.frames.clear, self.second.id)
        business_monitor.clear()

    def login(self, user):
        result = self.client.post('/api/v1/auth/login', json={'username': user.username, 'password': self.password})
        self.assertEqual(result.status_code, 200, 'App login failed; response withheld')
        return {'Authorization': 'Bearer ' + result.json()['token']}

    def bind(self):
        result = self.client.post('/api/v1/devices/bind', headers=self.headers, json={
            'username': self.user.username, 'password': self.password, 'device_code': self.device.device_code,
            'binding_code': '123456', 'device_type': 'master_cone'})
        self.assertEqual(result.status_code, 201, result.text)
        return result

    def status(self, **updates):
        return {**dict(uptime_ms=10000, armed=False, moving=False, action='stopped', e1=0, e2=0,
                    hold_capable=True, lamp_capable=True, deployment_capable=True, video_capable=True,
                    camera_online=True, deployment_state='idle', location=None), **updates}

    def exchange(self, status=None, event=None, **updates):
        self.seq += 1
        packet = dict(device_code=self.device.device_code, device_type='master_cone', boot_id=self.boot,
                      request_seq=self.seq, nonce='2' * 16, status=status or self.status(), **updates)
        if event:
            packet['event'] = event
        result = self.client.post('/device/exchange', json=packet)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def connect(self, **status):
        self.exchange()
        self.exchange(self.status(**status))

    def command(self, action, **values):
        self.operator_seq += 1
        return self.web.post(f'/api/v1/gateway/devices/{self.device.device_code}/command', headers=self.web_headers,
            json={'action': action, 'client_id': 'b' * 32, 'request_seq': self.operator_seq, **values})

    def test_bind_authentication_type_and_user_isolation(self):
        self.assertEqual(self.client.get('/api/v1/devices').status_code, 401)
        self.assertEqual(self.client.get('/api/v1/devices', headers=self.headers).json(), {'devices': []})
        bad = {'username': self.user.username, 'password': self.password, 'device_code': self.device.device_code, 'binding_code': '999999'}
        result = self.client.post('/api/v1/devices/bind', headers=self.headers, json=bad)
        self.assertEqual((result.status_code, result.json()['error']['code']), (400, 'invalid_binding_code'))
        self.bind()
        self.assertEqual(len(self.client.get('/api/v1/devices', headers=self.headers).json()['devices']), 1)
        self.assertEqual(self.client.get('/api/v1/devices', headers=self.other_headers).json(), {'devices': []})
        result = self.client.get('/api/v1/device/status', params={'deviceId': self.device.device_code}, headers=self.other_headers)
        self.assertEqual(result.status_code, 403)
        self.assertEqual(self.client.get('/api/v1/devices/bad-device', headers=self.headers).status_code, 404)

    def test_app_login_accepts_client_metadata_without_changing_authentication(self):
        self.user.account_type = 'app'
        self.admin.account_type = 'web'
        self.db.commit()
        packet = dict(username=self.user.username, password=self.password, client='android', appVersion='1.0.0')
        response = self.client.post('/api/v1/auth/login', json=packet)
        self.assertEqual(response.status_code, 200, 'App metadata login failed; response withheld')
        data = response.json()
        self.assertEqual(data['token'], data['access_token'])
        self.assertEqual(data['user']['id'], f'u-{self.user.id}')
        headers = {'Authorization': 'Bearer ' + data['token']}
        self.assertEqual(self.client.get('/api/v1/auth/profile', headers=headers).status_code, 200)
        self.assertEqual(self.client.post('/api/v1/auth/login', json={**packet, 'password': 'wrong-password'}).status_code, 401)
        self.assertEqual(self.client.post('/api/v1/auth/login', json={**packet, 'username': self.admin.username}).status_code, 403)
        for invalid in ({'role': 'admin'}, {'appVersion': {'nested': 'invalid'}}, {'client': 'x'*65}):
            self.assertEqual(self.client.post('/api/v1/auth/login', json={**packet, **invalid}).status_code, 400)
        self.assertEqual(self.web.post('/api/v1/auth/login', json=packet).status_code, 422)

    def test_binding_state_reaches_firmware_and_ack_requires_matching_device_report(self):
        initial = self.exchange()['binding']
        self.assertEqual(initial, dict(status='unbound', binding_id=None, user_id=None))
        response = self.bind().json()
        expected = dict(status='bound', binding_id=response['binding_id'], user_id=self.user.id)
        self.assertEqual(self.exchange()['binding'], expected)
        path = f'/api/v1/gateway/devices/{self.device.device_code}'
        self.assertFalse(self.web.get(path, headers=self.web_headers).json()['binding']['device_acknowledged'])
        self.exchange(self.status(binding_id=response['binding_id']))
        self.assertTrue(self.web.get(path, headers=self.web_headers).json()['binding']['device_acknowledged'])
        self.assertEqual(self.client.delete(f'/api/v1/devices/{self.device.device_code}', headers=self.headers).status_code, 204)
        unbound = self.exchange(self.status(binding_id=response['binding_id']))
        self.assertEqual(unbound['binding'], initial)
        self.assertFalse(self.web.get(path, headers=self.web_headers).json()['binding']['device_acknowledged'])
        self.exchange(self.status(binding_id=None))
        self.assertTrue(self.web.get(path, headers=self.web_headers).json()['binding']['device_acknowledged'])
        self.assertLessEqual(len(gateway.compact(unbound)), 4096)

    def test_app_legacy_triangle_default_resolves_registered_master_and_rejects_bad_code(self):
        packet = dict(username=self.user.username, password=self.password, device_code=self.device.device_code,
                      binding_code='incorrect', device_type='triangle')
        rejected = self.client.post('/api/v1/devices/bind', headers=self.headers, json=packet)
        self.assertEqual((rejected.status_code, rejected.json()['error']['code']), (400, 'invalid_binding_code'))
        response = self.client.post('/api/v1/devices/bind', headers=self.headers, json={**packet, 'binding_code': '123456'})
        self.assertEqual(response.status_code, 201, 'Legacy App default should resolve the registered device type')
        self.assertEqual(response.json()['device']['device_type'], 'master_cone')
        self.assertEqual(self.exchange()['binding']['binding_id'], response.json()['binding_id'])

    def test_device_code_is_canonical_across_protocol_app_queries_and_uploads(self):
        self.bind()
        self.connect()
        packet = self.exchange()
        self.assertEqual(packet['device_code'], self.device.device_code)
        self.assertNotIn('device_id', packet)
        for params in ({'device_code': self.device.device_code}, {'device_id': self.device.device_code}):
            result = self.client.get('/status', params=params, headers=self.web_headers)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()['device_code'], self.device.device_code)
            self.assertNotIn('device_id', result.json())
        for params in ({'device_code': self.device.device_code}, {'deviceId': self.device.device_code}):
            result = self.client.get('/api/v1/device/status', params=params, headers=self.headers)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()['device_code'], self.device.device_code)
        conflict = {'device_code': self.device.device_code, 'deviceId': self.second.device_code}
        self.assertEqual(self.client.get('/api/v1/device/status', params=conflict, headers=self.headers).status_code, 400)
        self.assertEqual(self.client.post('/api/v1/device/command', headers=self.headers, json={**conflict, 'type': 'stop'}).status_code, 400)
        result = self.client.post('/api/v1/device/command', headers=self.headers,
            json={'device_code': self.device.device_code, 'type': 'stop'})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['device_code'], self.device.device_code)
        uploaded = self.client.post('/api/v1/tasks', headers=self.headers, json={
            'id':'canonical-code-task','device_code':self.device.device_code,'kind':'fixed_distance','lane':2})
        self.assertEqual(uploaded.status_code, 201)
        self.assertEqual(uploaded.json()['device_code'], self.device.device_code)

    def test_device_exchange_provisions_binding_code_for_app_and_binding_confirmation(self):
        self.device.binding_code_hash = None
        self.db.commit()
        self.assertFalse(gateway.status_snapshot(self.db, self.device)['binding_code_configured'])
        first = self.exchange(binding_code='123456')
        self.assertEqual(first['binding']['status'], 'unbound')
        self.assertNotIn('binding_code', first)
        self.db.expire_all()
        digest = self.device.binding_code_hash
        self.assertTrue(verify_password('123456', digest))
        self.assertNotEqual(digest, '123456')
        self.assertTrue(gateway.status_snapshot(self.db, self.device)['binding_code_configured'])
        binding = self.bind().json()
        confirmed = self.exchange(status=self.status(binding_id=binding['binding_id']), binding_code='123456')
        self.assertEqual(confirmed['binding']['user_id'], self.user.id)
        snap = self.web.get('/api/v1/gateway/devices/' + self.device.device_code, headers=self.web_headers).json()
        self.assertTrue(snap['binding']['device_acknowledged'])
        self.assertTrue(snap['binding_code_configured'])
        self.db.expire_all()
        self.assertEqual(self.device.binding_code_hash, digest)
        logs = list(self.db.scalars(select(OperationLog).where(OperationLog.resource_id == self.device.id,
            OperationLog.resource_type == 'device', OperationLog.action == 'binding_code_initialized')))
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].details, {'source': 'device_exchange'})

    def test_device_exchange_cannot_rotate_a_configured_binding_code(self):
        digest = self.device.binding_code_hash
        self.exchange(binding_code='999999')
        self.exchange(binding_code=None)
        self.exchange()
        self.db.expire_all()
        self.assertEqual(self.device.binding_code_hash, digest)
        rejected = self.client.post('/api/v1/devices/bind', headers=self.headers, json={
            'username': self.user.username, 'password': self.password, 'device_code': self.device.device_code,
            'binding_code': '999999', 'device_type': 'master_cone'})
        self.assertEqual((rejected.status_code, rejected.json()['error']['code']), (400, 'invalid_binding_code'))
        self.bind()

    def test_missing_invalid_and_replayed_exchange_cannot_provision_binding_code(self):
        self.device.binding_code_hash = None
        self.db.commit()
        self.exchange()
        packet = dict(device_code=self.device.device_code, device_type='master_cone', boot_id=self.boot,
                      request_seq=self.seq + 1, nonce='2' * 16, status=self.status())
        for value in ['', 123456, True, 'x' * 129, {'binding_code': '123456'}]:
            result = self.client.post('/device/exchange', json={**packet, 'binding_code': value})
            self.assertEqual((result.status_code, result.json()['error']), (400, 'bad_request'))
        replay = self.client.post('/device/exchange', json={**packet, 'request_seq': self.seq, 'binding_code': '123456'})
        self.assertEqual((replay.status_code, replay.json()['error']), (400, 'replayed_request'))
        invalid = self.client.post('/device/exchange', json={**packet, 'binding_code': '123456',
            'event': {'command_id': 'a' * 32, 'action': 'ping', 'status': 'completed'}})
        self.assertEqual((invalid.status_code, invalid.json()['error']), (400, 'unknown_command_receipt'))
        self.db.expire_all()
        self.assertIsNone(self.device.binding_code_hash)

    def test_manual_owner_can_resync_existing_binding_and_unprovisioned_new_device_is_rejected(self):
        self.device.binding_code_hash = None
        self.db.commit()
        packet = dict(username=self.user.username, password=self.password, device_code=self.device.device_code,
                      binding_code='app-input', device_type='triangle')
        response = self.client.post('/api/v1/devices/bind', headers=self.headers, json=packet)
        self.assertEqual((response.status_code, response.json()['error']['code']), (400, 'binding_code_not_configured'))
        assigned = self.web.put('/api/v1/device-bindings', headers=self.web_headers, json={
            'user_id': self.user.id, 'device_id': self.device.id,
            'expected_user_binding_id': None, 'expected_device_binding_id': None})
        self.assertEqual(assigned.status_code, 200)
        response = self.client.post('/api/v1/devices/bind', headers=self.headers, json=packet)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['binding_id'], assigned.json()['binding_id'])
        self.assertEqual(self.client.post('/api/v1/devices/bind', headers=self.headers,
            json={**packet, 'password': 'wrong-password'}).status_code, 401)

    def test_explicit_app_and_platform_accounts_enforce_client_access(self):
        self.user.account_type = 'app'
        self.admin.account_type = 'web'
        self.db.commit()
        app_login = self.client.post('/api/v1/auth/login', json={'username': self.user.username, 'password': self.password})
        self.assertEqual(app_login.status_code, 200)
        self.assertEqual(app_login.json()['user']['account_type'], 'app')
        rejected = self.web.post('/api/v1/auth/login', json={'username': self.user.username, 'password': self.password})
        self.assertEqual((rejected.status_code, rejected.json()['error']['code']), (403, 'ACCOUNT_CLIENT_MISMATCH'))
        forged = {'Authorization': 'Bearer ' + create_access_token(self.user.id)}
        self.assertEqual(self.web.get('/api/v1/devices', headers=forged).status_code, 403)
        self.assertEqual(self.client.post('/api/v1/auth/login', json={'username': self.admin.username, 'password': self.password}).status_code, 403)
        self.assertEqual(self.web.post('/api/v1/auth/login', json={'username': self.admin.username, 'password': self.password}).status_code, 200)
        self.assertEqual(self.web.post('/api/v1/auth/login', json={'username': self.admin.username, 'password': self.password, 'client_type': 'app'}).status_code, 403)
        self.bind()
        self.connect()
        self.assertEqual(self.client.get('/api/v1/device/status', params={'deviceId': self.device.device_code}, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get('/api/v1/devices', headers=self.other_headers).json(), {'devices': []})

    def test_admin_creates_app_and_platform_accounts_without_changing_legacy_users(self):
        self.assertEqual(self.user.account_type, 'both')
        for purpose, role in [('app', 'viewer'), ('web', 'operator')]:
            name = purpose + '-' + secrets.token_hex(6)
            response = self.web.post('/api/v1/users', headers=self.web_headers, json={
                'username': name, 'password': self.password, 'confirm_password': self.password,
                'role': role, 'account_type': purpose})
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.json()['account_type'], purpose)
            self.assertNotIn(self.password, response.text)
            app_result = self.client.post('/api/v1/auth/login', json={'username': name, 'password': self.password})
            web_result = self.web.post('/api/v1/auth/login', json={'username': name, 'password': self.password})
            self.assertEqual(app_result.status_code, 200 if purpose == 'app' else 403)
            self.assertEqual(web_result.status_code, 200 if purpose == 'web' else 403)
            if purpose == 'web':
                assignment = self.web.put('/api/v1/device-bindings', headers=self.web_headers, json={
                    'user_id': response.json()['id'], 'device_id': self.device.id,
                    'expected_user_binding_id': None, 'expected_device_binding_id': None})
                self.assertEqual(assignment.status_code, 403)
        invalid = self.web.post('/api/v1/users', headers=self.web_headers, json={
            'username': 'invalid-' + secrets.token_hex(6), 'password': self.password, 'confirm_password': self.password,
            'role': 'admin', 'account_type': 'app'})
        self.assertEqual(invalid.status_code, 422)

    def test_unwrapped_exchange_extensions_sequence_boot_and_web_position(self):
        self.connect()
        location = {'latitude': 30.5, 'longitude': 104.1, 'recorded_at': gateway.utc().isoformat(), 'coordinate_system': 'WGS84', 'fix_age_ms': 10}
        result = self.exchange(self.status(location=location, firmware_extension={'mode': 'new'}))
        self.assertEqual(result['nonce'], '2' * 16)
        self.assertIsNone(result['command'])
        self.assertLessEqual(len(gateway.compact(result)), 4096)
        state = self.db.get(GatewayDevice, self.device.id)
        self.assertEqual(state.status['firmware_extension']['mode'], 'new')
        self.assertEqual(self.db.scalar(select(func.count()).select_from(DevicePosition).where(DevicePosition.device_id == self.device.id)), 1)
        status = self.web.get('/api/v1/device-statuses', headers=self.web_headers).json()
        current = next(row for row in status if row['device_id'] == self.device.id)
        self.assertEqual(current['current_position']['coordinates'], [104.1, 30.5])
        packet = dict(device_id=self.device.device_code, device_type='master_cone', boot_id=self.boot, request_seq=self.seq, nonce='2'*16, status=self.status())
        self.assertEqual(self.client.post('/device/exchange', json=packet).status_code, 400)
        old = self.boot; self.boot = '3'*16
        self.exchange()
        packet.update(boot_id=old, request_seq=self.seq + 1)
        self.assertEqual(self.client.post('/device/exchange', json=packet).status_code, 400)

    def test_first_handshake_blocks_commands_and_device_ack_is_idempotent(self):
        self.exchange()
        self.assertEqual(self.command('arm').status_code, 400)
        self.exchange()
        result = self.command('arm')
        self.assertEqual(result.status_code, 202, result.text)
        identifier = result.json()['command_id']
        command = self.exchange()['command']
        self.assertEqual(command['command_id'], identifier)
        ack = {'command_id': identifier, 'action': 'arm', 'status': 'accepted', 'reason': 'armed'}
        self.assertIsNone(self.exchange(self.status(armed=True), ack)['command'])
        self.exchange(self.status(armed=True), ack)
        row = self.db.get(GatewayCommand, identifier)
        self.assertEqual(len(row.receipts), 1)

    def test_stop_supersedes_route_and_stale_renew_cannot_restart(self):
        self.connect(armed=True)
        held = self.command('forward', mode='hold', phase='start', hold_id='d'*32)
        self.assertEqual(held.status_code, 202, held.text)
        first = self.exchange(self.status(armed=True))['command']
        second = self.exchange(self.status(armed=True))['command']
        self.assertEqual(first['command_id'], second['command_id'])
        self.assertGreater(second['seq'], first['seq'])
        self.assertLessEqual(second['duration_ms'], first['duration_ms'])
        stopped = self.command('stop', mode='hold', phase='end', hold_id='d'*32)
        self.assertEqual(stopped.status_code, 202)
        self.assertEqual(self.command('forward', mode='hold', phase='renew', hold_id='d'*32).status_code, 400)
        self.assertEqual(self.exchange(self.status(armed=True))['command']['action'], 'stop')

    def test_expired_hold_does_not_extend_with_polling(self):
        self.connect(armed=True)
        self.command('forward', mode='hold', phase='start', hold_id='d'*32)
        state = self.db.get(GatewayDevice, self.device.id)
        state.hold = {**state.hold, 'deadline': gateway.utc().timestamp() - 1}
        self.db.commit()
        self.assertEqual(self.exchange(self.status(armed=True))['command']['action'], 'stop')
        self.assertIsNone(self.db.get(GatewayDevice, self.device.id).hold)
        # Even if UTC appears in the future, the monotonic lease is authoritative.
        self.assertLess(gateway.hold_remaining({'deadline': gateway.utc().timestamp() + 20,
                         'monotonic_deadline': gateway.time.monotonic() - 1}), 0)

    def test_app_task_arms_then_delivers_route_and_tracks_real_completion(self):
        self.bind(); self.connect(online=False, history=['untrusted-extension'])
        result = self.client.post('/api/v1/device/command', headers=self.headers, json={
            'deviceId': self.device.device_code, 'type': 'task_start', 'kind': 'fixed_distance', 'targetM': .3, 'lane': 2})
        self.assertEqual(result.status_code, 200, result.text)
        view=self.client.get('/api/v1/device/status',params={'deviceId':self.device.device_code},headers=self.headers).json()
        self.assertTrue(view['online'])
        self.assertIsInstance(view['history'][0],dict)
        pending=view['task']
        self.assertEqual(pending['status'],'pending')
        arm = self.exchange()['command']; self.assertEqual(arm['action'], 'arm')
        deploy = self.exchange(self.status(armed=True), {'command_id': arm['command_id'], 'action': 'arm', 'status': 'accepted'})['command']
        self.assertEqual(deploy['steps'], [{'action': 'forward', 'value': 30}])
        self.assertNotIn('_app', deploy)
        self.exchange(self.status(armed=False, deployment_state='deployed', deployment_id=deploy['command_id'], deployment_step=1, deployment_total=1),
                      {'command_id': deploy['command_id'], 'action': 'deploy', 'status': 'completed'})
        task = self.client.get('/api/v1/device/status', params={'deviceId': self.device.device_code}, headers=self.headers).json()['task']
        self.assertEqual((task['status'], task['lane'], task['progress']), ('done', 2, 1))
        recovered=self.client.post('/api/v1/device/command',headers=self.headers,
            json={'deviceId':self.device.device_code,'type':'recover'})
        self.assertEqual(recovered.status_code,200,recovered.text)

    def test_route_limits_and_deploy_blocks_other_motion(self):
        self.connect(armed=True)
        result = self.command('deploy', steps=[{'action': 'forward', 'value': 501}])
        self.assertEqual(result.status_code, 422)
        result = self.command('deploy', steps=[{'action': 'forward', 'value': 30}])
        self.assertEqual(result.status_code, 202)
        self.assertEqual(self.command('left').status_code, 400)
        self.assertEqual(self.command('stop').status_code, 202)

    def test_observed_app_fixed_distance_segments_deliver_five_metres_after_arm(self):
        self.bind(); self.connect()
        packet = {'type': 'task_start', 'kind': 'fixed_distance', 'mode': 'auto', 'light': 'blink',
                  'segments': [{'action': 'fwd', 'value': 5}], 'lane': 1,
                  'deviceId': self.device.device_code, 'ts': 1792408452968}
        result = self.client.post('/api/v1/device/command', headers=self.headers, json=packet)
        self.assertEqual(result.status_code, 200, result.text)
        arm = self.exchange()['command']
        self.assertEqual(arm['action'], 'arm')
        deploy = self.exchange(self.status(armed=True), {'command_id': arm['command_id'], 'action': 'arm', 'status': 'accepted'})['command']
        self.assertEqual(deploy['steps'], [{'action': 'forward', 'value': 500}])
        self.assertNotIn('mode', deploy)
        self.assertNotIn('light', deploy)
        saved = self.db.get(GatewayCommand, deploy['command_id'])
        self.assertEqual((saved.payload['_app']['requested_mode'], saved.payload['_app']['requested_light']), ('auto', 'blink'))
        self.exchange(self.status(armed=False, deployment_state='deployed', deployment_id=deploy['command_id'], deployment_step=1, deployment_total=1),
            {'command_id': deploy['command_id'], 'action': 'deploy', 'status': 'completed'})
        task = self.client.get('/api/v1/device/status', params={'device_code': self.device.device_code}, headers=self.headers).json()['task']
        self.assertEqual((task['status'], task['lane'], task['progress']), ('done', 1, 1))
        rows = list(business_monitor.rows)
        incoming = next(row for row in rows if row['path'] == '/api/v1/device/command')
        self.assertEqual(json.loads(incoming['content'])['segments'], packet['segments'])
        self.assertTrue(any(json.loads(row['response_content']).get('command', {}).get('steps') == deploy['steps']
            for row in rows if row['path'] == '/device/exchange' and json.loads(row['response_content']).get('command')))

    def test_invalid_app_segments_do_not_enqueue_partial_motion(self):
        self.bind(); self.connect(armed=True)
        initial = self.db.scalar(select(func.count()).select_from(GatewayCommand).where(GatewayCommand.device_id == self.device.id))
        base = {'device_code': self.device.device_code, 'type': 'task_start', 'kind': 'fixed_distance', 'lane': 1}
        cases = [({'segments': [{'action': 'fwd', 'value': 10}]}, 409, 'route_exceeds_firmware_budget'),
                 ({'segments': [{'action': 'fwd', 'value': 5}], 'targetM': 4}, 400, 'bad_request'),
                 ({'segments': [{'action': 'fwd', 'value': 5}], 'steps': [{'action': 'forward', 'value': 5}]}, 400, 'bad_request'),
                 ({'segments': [{'action': 'fwd', 'value': True}]}, 400, 'bad_request'),
                 ({'segments': [{'action': 'left', 'value': 5}]}, 400, 'bad_request')]
        for extra, status, error in cases:
            result = self.client.post('/api/v1/device/command', headers=self.headers, json={**base, **extra})
            self.assertEqual((result.status_code, result.json()['accepted'], result.json()['reason']), (200, False, 'param_out_of_range' if error == 'bad_request' else error))
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand).where(GatewayCommand.device_id == self.device.id)), initial)

    def test_app_total_and_segments_are_validated_before_command_is_queued(self):
        self.bind(); self.connect()
        packet = {'type': 'task_start', 'kind': 'fixed_distance', 'targetM': 20, 'mode': 'auto',
                  'light': 'blink', 'segments': [{'action': 'fwd', 'value': 20}], 'lane': 1,
                  'device_code': self.device.device_code, 'ts': 1792412329496}
        result = self.client.post('/api/v1/device/command', headers=self.headers, json=packet)
        self.assertEqual((result.status_code, result.json()['accepted'], result.json()['reason']), (200, False, 'route_exceeds_firmware_budget'))
        self.assertIn('240.4秒', result.json()['message'])
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand).where(GatewayCommand.device_id == self.device.id)), 0)
        accepted = self.client.post('/api/v1/device/command', headers=self.headers, json={
            **packet, 'targetM': 5, 'segments': [{'action': 'fwd', 'value': 5}]})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        arm = self.exchange()['command']
        self.assertEqual(arm['action'], 'arm')
        route = self.exchange(self.status(armed=True), {'command_id': arm['command_id'], 'action': 'arm', 'status': 'accepted'})['command']
        self.assertEqual(route['steps'], [{'action': 'forward', 'value': 500}])
        self.assertEqual(self.db.get(GatewayCommand, route['command_id']).payload['_app']['lane'], 1)

    def test_segmented_plan_waits_for_confirmation_then_rearms_next_segment(self):
        self.bind(); self.connect(armed=True)
        result = self.client.post('/api/v1/device/command', headers=self.headers, json={
            'deviceId':self.device.device_code,'type':'task_start','id':'segments-one','kind':'segmented','lane':4,
            'segments':[[{'action':'forward','value':20}],[{'action':'forward','value':30}]]})
        self.assertEqual(result.status_code,200,result.text)
        first=self.exchange(self.status(armed=True))['command']
        self.exchange(self.status(armed=False,deployment_state='deployed',deployment_id=first['command_id'],deployment_step=1,deployment_total=1),
            {'command_id':first['command_id'],'action':'deploy','status':'completed'})
        current=self.client.get('/api/v1/device/status',params={'deviceId':self.device.device_code},headers=self.headers).json()['task']
        self.assertEqual(current['status'],'awaiting_confirm')
        self.assertIsNone(self.exchange()['command'])
        confirmed=self.client.post('/api/v1/device/command',headers=self.headers,json={'deviceId':self.device.device_code,'type':'segment_confirm','taskId':'segments-one'})
        self.assertEqual(confirmed.status_code,200,confirmed.text)
        arm=self.exchange()['command']
        self.assertEqual(arm['action'],'arm')
        second=self.exchange(self.status(armed=True),{'command_id':arm['command_id'],'action':'arm','status':'accepted'})['command']
        self.assertEqual(second['steps'],[{'action':'forward','value':30}])
        self.assertNotEqual(first['command_id'],second['command_id'])

    def test_multichunk_order_retries_and_final_checksum(self):
        self.connect()
        identifier=self.command('snapshot').json()['command_id']
        jpeg=b'\xff\xd8'+b'x'*1300+b'\xff\xd9'
        final={'chunk_index':1,'data':base64.b64encode(jpeg[1024:]).decode(),'metadata':None}
        self.assertEqual(self.upload_image(identifier,jpeg,packet_override=final).status_code,400)
        first=self.upload_image(identifier,jpeg)
        self.assertEqual(first.status_code,200,first.text)
        self.assertFalse(first.json()['complete'])
        self.assertFalse(self.upload_image(identifier,jpeg).json()['complete'])
        complete=self.upload_image(identifier,jpeg,packet_override=final)
        self.assertEqual(complete.status_code,200,complete.text)
        self.assertTrue(complete.json()['complete'])
        self.assertEqual(self.db.get(GatewayMedia,identifier).content,jpeg)

    def test_multipart_snapshot_persists_actual_jpeg_without_inventing_position(self):
        self.bind()
        jpeg=b'\xff\xd8multipart-fixture\xff\xd9'
        result=self.client.post('/api/v1/snapshots',headers=self.headers,
            data={'id':'multipart-one','deviceId':self.device.device_code,'lane':'5'},
            files={'image':('real.jpg',jpeg,'image/jpeg')})
        self.assertEqual(result.status_code,201,result.text)
        self.assertIsNone(result.json()['eventId'])
        self.assertTrue(result.json()['url'].startswith('http://testserver/'))
        row = next(row for row in business_monitor.rows if row['trace_id'] == result.headers['x-trace-id'])
        self.assertEqual((row['username'], row['device_code']), (self.user.username, self.device.device_code))
        metadata = json.loads(row['content'])
        self.assertEqual(metadata['fields']['lane'], 5)
        self.assertEqual(metadata['image']['bytes'], len(jpeg))
        self.assertNotIn('multipart-fixture', row['content'])
        self.assertEqual(self.client.get(result.json()['url'],headers=self.headers).content,jpeg)

    def test_native_unbind_atomically_stops_old_owner_hold_and_video(self):
        self.bind(); self.connect(armed=True)
        self.command('forward',mode='hold',phase='start',hold_id='d'*32)
        gateway.video_mode(self.db,self.user,self.device.device_code,True)
        binding=self.db.scalar(select(DeviceBinding).where(DeviceBinding.user_id==self.user.id,DeviceBinding.binding_status=='active'))
        result=self.web.delete(f'/api/v1/device-bindings/{binding.id}',headers=self.headers)
        self.assertEqual(result.status_code,200,result.text)
        state=self.db.get(GatewayDevice,self.device.id)
        self.assertIsNone(state.hold)
        self.assertFalse(state.video_enabled)
        self.assertEqual(self.exchange(self.status(armed=True))['command']['action'],'disarm')
        self.assertEqual(self.client.get('/api/v1/device/status',params={'deviceId':self.device.device_code},headers=self.headers).status_code,403)

    def test_mjpeg_outputs_only_real_frame_and_finishes_when_preview_stops(self):
        from app.api.gateway import video_response
        self.bind(); self.connect()
        gateway.video_mode(self.db,self.user,self.device.device_code,True)
        jpeg=b'\xff\xd8mjpeg-fixture\xff\xd9'
        gateway.frames.publish(self.device.id,'e'*32,jpeg,hashlib.sha256(jpeg).hexdigest(),{})
        async def disconnected(): return False
        request=SimpleNamespace(headers={'authorization':self.headers['Authorization']},cookies={},is_disconnected=disconnected)
        response=video_response(self.device,request,self.db)
        async def run():
            first=await anext(response.body_iterator)
            self.assertIn(jpeg,first)
            self.assertIn(b'X-Frame-Sequence: 1',first)
            gateway.video_mode(self.db,self.user,self.device.device_code,False)
            self.assertEqual(await anext(response.body_iterator),b'--cone-video--\r\n')
            with self.assertRaises(StopAsyncIteration): await anext(response.body_iterator)
        with patch('app.api.gateway.get_session_factory',return_value=lambda:self.db):
            asyncio.run(run())

    def test_reboot_and_server_session_changes_cancel_old_commands(self):
        self.connect(armed=True)
        identifier = self.command('forward').json()['command_id']
        self.boot = '3'*16
        self.assertIsNone(self.exchange()['command'])
        self.assertEqual(self.db.get(GatewayCommand, identifier).status, 'cancelled')
        self.exchange()
        self.command('arm')
        with patch.object(gateway, 'SERVER_SESSION', 'f'*32):
            self.assertIsNone(self.exchange()['command'])

    def test_lighting_is_separate_from_emergency_stop(self):
        self.connect()
        result = self.web.post(f'/api/v1/gateway/devices/{self.device.device_code}/lighting-test', headers=self.web_headers, json={})
        self.assertEqual(result.status_code, 202, result.text)
        identifier = result.json()['command_id']
        self.command('stop')
        response = self.exchange()
        self.assertEqual(response['command']['action'], 'stop')
        self.assertEqual(response['lighting_command']['command_id'], identifier)
        self.exchange(self.status(lighting={'test_id': identifier, 'test_status': 'completed'}))
        self.assertEqual(self.db.get(GatewayCommand, identifier).status, 'completed')

    def upload_image(self, image_id, jpeg, kind='snapshot', *, packet_override=None):
        size = 2048 if kind == 'video' else 1024
        self.seq += 1
        packet = dict(device_id=self.device.device_code, device_type='master_cone', boot_id=self.boot, request_seq=self.seq, nonce='2'*16,
            image_id=image_id, total_bytes=len(jpeg), chunk_count=(len(jpeg)+size-1)//size, chunk_index=0,
            sha256=hashlib.sha256(jpeg).hexdigest(), kind=kind, chunk_size=size, metadata={'location': None},
            data=base64.b64encode(jpeg[:size]).decode())
        packet.update(packet_override or {})
        if kind == 'video':
            content = base64.b64decode(packet.pop('data'))
            meta = gateway.compact(packet)
            return self.client.post('/device/video-chunk', content=b'SCV0'+len(meta).to_bytes(2,'big')+meta+content, headers={'Content-Type':'application/octet-stream'})
        return self.client.post('/device/image', json=packet)

    def test_snapshot_checksum_persistence_retry_and_device_isolation(self):
        self.connect()
        identifier = self.command('snapshot').json()['command_id']
        jpeg = b'\xff\xd8' + b'actual-jpeg-fixture' * 10 + b'\xff\xd9'
        result = self.upload_image(identifier, jpeg)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['device_code'], self.device.device_code)
        self.assertNotIn('device_id', result.json())
        self.assertTrue(result.json()['complete'])
        self.assertEqual(self.upload_image(identifier, jpeg).status_code, 200)
        conflict = self.upload_image(identifier, jpeg[:-3] + b'x\xff\xd9')
        self.assertEqual(conflict.status_code, 400)
        media = self.web.get(f'/api/v1/gateway/media/{identifier}.jpg', headers=self.web_headers)
        self.assertEqual(media.content, jpeg)
        self.assertEqual(media.headers['x-device-code'], self.device.device_code)
        self.assertEqual(self.db.get(GatewayCommand, identifier).status, 'completed')
        self.assertEqual(self.client.get(f'/snapshot/{identifier}.jpg').status_code, 401)

    def test_app_udp_scu1_to_spv1_http_snapshots_and_logout(self):
        import socket
        from app.services.app_video_udp import AppVideoUdpServer
        from app.services.udp_video import UdpVideoListener
        from test_udp_video import packets
        from test_app_video_udp import receive_json, receive_frame, send_json
        self.bind(); self.connect(video_transport='udp')
        jpeg = (Path(__file__).parent / 'fixtures/business-chain.jpg').read_bytes()
        token = self.headers['Authorization'][7:]
        events = []

        async def run():
            relay = AppVideoUdpServer(on_event=lambda value, *args: events.append(value))
            uplink = UdpVideoListener(gateway.udp_video)
            await relay.start('127.0.0.1', 0)
            await uplink.start('127.0.0.1', 0)
            # The transaction fixture shares one connection; production uses a
            # separate Session per worker. Manually refresh to avoid concurrent
            # fixture use while exercising the real authorization functions.
            relay.tasks[1].cancel()
            await asyncio.gather(relay.tasks[1], return_exceptions=True)
            client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            client.bind(('127.0.0.1', 0)); client.setblocking(False)
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                target = f'/api/v1/device/video/stream?device_code={self.device.device_code}&token={token}'
                await send_json(client, ('127.0.0.1', relay.port), dict(v=1, t='sub', cid='realchain01', target=target))
                ack = await receive_json(client)
                self.assertEqual((ack['status'], ack['format']), (200, 'image/jpeg'))
                self.assertTrue(self.db.get(GatewayDevice, self.device.id).video_enabled)
                before = (self.db.get(GatewayDevice, self.device.id).request_seq,
                          self.db.get(GatewayDevice, self.device.id).last_seen_at)
                for packet in reversed(packets(jpeg, code=self.device.device_code, boot=self.boot)):
                    sender.sendto(packet, ('127.0.0.1', gateway.udp_video.port))
                frame_id, delivered = await receive_frame(client, ack['sid'])
                self.assertEqual(delivered, jpeg)
                self.assertEqual(frame_id, 1)
                self.assertEqual((self.db.get(GatewayDevice, self.device.id).request_seq,
                                  self.db.get(GatewayDevice, self.device.id).last_seen_at), before)
                image = self.client.get('/api/v1/device/video/snapshot.jpg', headers=self.headers,
                    params={'device_code':self.device.device_code})
                self.assertEqual((image.status_code, image.content), (200, jpeg))
                self.assertEqual(self.client.get('/api/v1/device/video/stream', headers=self.headers,
                    params={'device_code':self.device.device_code}).status_code, 404)
                devices = self.client.get('/api/v1/devices', headers=self.headers).json()['devices']
                self.assertTrue(devices[0]['videoUrl'].startswith('udp://'))
                saved = self.client.post('/api/v1/snapshots', headers=self.headers, json={
                    'id':'udp-snapshot', 'device_code':self.device.device_code, 'lane':1,
                    'lat':30.5,'lng':104.1,'taskName':'UDP视频回归'})
                self.assertEqual(saved.status_code, 201, saved.text)
                self.assertTrue(saved.json()['url'].startswith('http://'))
                risks = self.client.get('/api/v1/risks?lat=30.5&lng=104.1&radiusKm=2', headers=self.headers).json()['risks']
                risk = next(item for item in risks if item['id'] == str(saved.json()['eventId']))
                self.assertTrue(risk['hasVideo'])
                self.assertTrue(risk['videoUrl'].startswith('udp://'))
                self.assertTrue(all(url.startswith('http://') for url in risk['photoUrls']))
                self.assertEqual(self.client.post('/api/v1/auth/logout', headers=self.headers).status_code, 204)
                await relay._refresh()
                error = await receive_json(client)
                self.assertEqual(error['status'], 401)
                self.assertFalse(relay.sessions)
            finally:
                client.close(); sender.close()
                await relay.stop()
                await uplink.stop()
        with patch('app.db.session.get_session_factory', return_value=lambda: self.db):
            asyncio.run(run())
        self.assertNotIn(token, json.dumps(events))
        self.assertTrue(any(row['event'] == 'frame' for row in events))

    def test_app_udp_real_auth_and_ownership_revalidation(self):
        from app.core.errors import APIError
        from app.services.app_video_udp import authorize_subscription, validate_subscriptions
        self.bind(); self.connect(video_transport='udp')
        with patch('app.db.session.get_session_factory', return_value=lambda: self.db):
            for token, code, status in [(self.other_headers['Authorization'][7:], self.device.device_code, 403),
                    (self.web_headers['Authorization'][7:], self.device.device_code, 401),
                    ('not-a-jwt', self.device.device_code, 401),
                    (self.headers['Authorization'][7:], 'MISSING-UDP-DEVICE', 404)]:
                with self.assertRaises(APIError) as caught:
                    authorize_subscription(token, code)
                self.assertEqual(caught.exception.status, status)
            grant = authorize_subscription(self.headers['Authorization'][7:], self.device.device_code)
            self.assertIsNone(validate_subscriptions({1:grant})[1])
            self.assertEqual(self.client.delete('/api/v1/devices/'+self.device.device_code,
                headers=self.headers).status_code, 204)
            self.assertEqual(validate_subscriptions({1:grant})[1].status, 403)

    def test_udp_real_socket_to_cloud_preview_and_existing_app_image(self):
        import socket
        from test_udp_video import packets
        from app.services.udp_video import UdpVideoListener
        from app.api.gateway import video_response
        self.bind(); self.connect(video_transport='udp')
        start = self.web.post(f'/api/v1/gateway/devices/{self.device.device_code}/video/start', headers=self.web_headers, json={})
        self.assertEqual(start.status_code, 200, start.text)
        response = self.exchange(status=self.status(video_transport='udp'))
        self.assertEqual(response['video'], {'enabled': True, 'frame_interval_ms': 100})
        state = self.db.get(GatewayDevice, self.device.id)
        before = (state.request_seq, state.last_seen_at, state.hold)
        jpeg = (Path(__file__).parent / 'fixtures/business-chain.jpg').read_bytes()
        received = None

        async def upload():
            ready = asyncio.Event()
            def complete(result, *args):
                nonlocal received
                received = result['udp']
                ready.set()
            listener = UdpVideoListener(gateway.udp_video, complete)
            await listener.start('127.0.0.1', 0)
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                for packet in reversed(packets(jpeg, code=self.device.device_code, boot=self.boot)):
                    sender.sendto(packet, ('127.0.0.1', gateway.udp_video.port))
                await asyncio.wait_for(ready.wait(), 2)
            finally:
                sender.close()
                await listener.stop()

        asyncio.run(upload())
        self.assertEqual(received['frames'], 1)
        self.assertEqual(gateway.frames.get(self.device.id)['jpeg'], jpeg)
        self.assertEqual((state.request_seq, state.last_seen_at, state.hold), before)
        snapshot = self.client.get('/api/v1/device/video/snapshot.jpg', headers=self.headers, params={'device_code': self.device.device_code})
        self.assertEqual(snapshot.status_code, 200)
        self.assertEqual(snapshot.content, jpeg)
        self.assertEqual(self.client.get('/api/v1/device/video/snapshot.jpg', headers=self.other_headers,
            params={'device_code': self.device.device_code}).status_code, 403)
        async def disconnected(): return False
        request = SimpleNamespace(headers={'authorization': self.web_headers['Authorization']}, cookies={}, is_disconnected=disconnected)
        response = video_response(self.device, request, self.db)
        async def preview():
            first = await anext(response.body_iterator)
            self.assertIn(jpeg, first)
            self.assertIn(b'Content-Type: image/jpeg', first)
            await response.body_iterator.aclose()
        with patch('app.api.gateway.get_session_factory', return_value=lambda: self.db):
            asyncio.run(preview())

    def test_udp_stopping_preview_and_boot_change_reject_old_frames(self):
        from test_udp_video import packets
        self.bind(); self.connect(video_transport='udp')
        gateway.video_mode(self.db, self.user, self.device.device_code, True)
        jpeg = b'\xff\xd8' + b'x' * 1100 + b'\xff\xd9'
        data = packets(jpeg, code=self.device.device_code, boot=self.boot)
        gateway.udp_video.receive(data[0])
        gateway.video_mode(self.db, self.user, self.device.device_code, False)
        self.assertIsNone(gateway.udp_video.receive(data[1]))
        self.assertIsNone(gateway.frames.get(self.device.id))
        gateway.video_mode(self.db, self.user, self.device.device_code, True)
        for packet in packets(jpeg, seq=2, code=self.device.device_code, boot=self.boot):
            gateway.udp_video.receive(packet)
        status = self.web.get(f'/api/v1/gateway/devices/{self.device.device_code}', headers=self.web_headers)
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()['video']['transport'], 'udp')
        self.assertEqual(status.json()['video']['udp']['frames'], 1)
        self.boot = '3' * 16
        self.exchange(status=self.status(video_transport='udp'))
        for packet in packets(jpeg, seq=3, code=self.device.device_code, boot='1' * 16):
            self.assertIsNone(gateway.udp_video.receive(packet))
        self.assertIsNone(gateway.frames.get(self.device.id))
        self.assertFalse(self.db.get(GatewayDevice, self.device.id).video_enabled)

    def test_udp_unbind_revokes_partial_frames_and_does_not_change_commands(self):
        from test_udp_video import packets
        self.bind(); self.connect(video_transport='udp')
        gateway.video_mode(self.db, self.user, self.device.device_code, True)
        data = packets(b'\xff\xd8' + b'x' * 1100 + b'\xff\xd9', code=self.device.device_code, boot=self.boot)
        gateway.udp_video.receive(data[0])
        self.command('arm')
        delivered = self.exchange(status=self.status(video_transport='udp'))
        self.assertEqual(delivered['command']['action'], 'arm')
        self.assertIsNotNone(gateway.udp_video.receive(data[1]))
        gateway.cancel_binding_control(self.db, self.device.id)
        self.db.commit()
        for packet in packets(b'\xff\xd8small\xff\xd9', seq=2, code=self.device.device_code, boot=self.boot):
            self.assertIsNone(gateway.udp_video.receive(packet))
        self.assertIsNone(gateway.frames.get(self.device.id))

    def test_scv0_real_video_frame_and_app_snapshot_becomes_candidate_risk(self):
        self.bind(); self.connect()
        result = self.web.post(f'/api/v1/gateway/devices/{self.device.device_code}/video/start', headers=self.web_headers, json={})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(self.exchange()['video']['enabled'])
        jpeg = b'\xff\xd8frame\xff\xd9'
        result = self.upload_image('e'*32, jpeg, 'video')
        self.assertEqual(result.status_code, 200, result.text)
        row = next(row for row in business_monitor.rows if row['trace_id'] == result.headers['x-trace-id'])
        self.assertEqual((row['client_kind'], row['device_code'], row['image_id']), ('device', self.device.device_code, 'e'*32))
        self.assertEqual(json.loads(row['content'])['format'], 'SCV0')
        self.assertEqual(gateway.frames.get(self.device.id)['jpeg'], jpeg)
        result = self.client.post('/api/v1/snapshots', headers=self.headers, json={
            'id': 'snap-one', 'deviceId': self.device.device_code, 'lane': 3, 'taskName': '现场作业', 'lat': 30.5, 'lng': 104.1})
        self.assertEqual(result.status_code, 201, result.text)
        event = self.db.get(Event, result.json()['eventId'])
        self.assertEqual((event.lane, event.event_status), (3, 'pending'))
        media_url = result.json()['url']
        self.assertEqual(self.client.get(media_url, headers=self.headers).content, jpeg)
        self.assertEqual(self.client.get(media_url, headers=self.other_headers).status_code, 403)
        risks = self.client.get('/api/v1/risks?lat=30.5&lng=104.1&radiusKm=2', headers=self.headers)
        self.assertEqual(risks.status_code, 200, risks.text)
        self.assertTrue(any(item['lane'] == 3 and not item['confirmed'] for item in risks.json()['risks']))
        self.assertEqual(self.client.get('/api/v1/risks?lat=30.5&lng=104.1&radiusKm=2', headers=self.other_headers).json()['risks'], [])
        # Operators can inspect the actual image before publishing a candidate.
        path = f'/api/v1/events/{event.id}/evidence'
        self.assertEqual(self.web.get(path).status_code, 401)
        self.assertEqual(self.web.get(path, headers=self.headers).status_code, 403)
        operator = {'Authorization': 'Bearer ' + create_access_token(self.other.id)}
        evidence = self.web.get(path, headers=operator)
        self.assertEqual(evidence.status_code, 200, evidence.text)
        item = evidence.json()['items'][0]
        self.assertEqual(evidence.json()['total'], 1)
        self.assertEqual(item['device_code'], self.device.device_code)
        self.assertEqual(item['sha256'], hashlib.sha256(jpeg).hexdigest())
        original = self.web.get(item['image_url'], headers=operator)
        self.assertEqual(original.content, jpeg)
        self.assertEqual(original.headers['cache-control'], 'no-store')
        self.assertEqual(self.web.get(item['image_url'], headers=self.other_headers).status_code, 403)
        self.assertEqual(self.web.get(f'/api/v1/events/{event.id}/evidence/9223372036854775807.jpg', headers=operator).status_code, 404)
        for action in ('activate', 'request-close', 'close'):
            result = self.web.post(f'/api/v1/events/{event.id}/{action}', headers=operator, json={'description':'现场核验夹具'})
            self.assertEqual(result.status_code, 200, result.text)
            if action == 'activate':
                visible = self.client.get('/api/v1/risks?lat=30.5&lng=104.1&radiusKm=2', headers=self.other_headers).json()['risks']
                self.assertTrue(any(item['confirmed'] for item in visible))
        self.assertEqual(self.client.get('/api/v1/risks?lat=30.5&lng=104.1&radiusKm=2', headers=self.headers).json()['risks'], [])

    def test_operational_overview_counts_real_contact_and_receipts_without_mixing_app_claims(self):
        path = '/api/v1/gateway/overview'
        self.assertEqual(self.web.get(path).status_code, 401)
        self.assertEqual(self.web.get(path, headers=self.headers).status_code, 403)
        operator = {'Authorization': 'Bearer ' + create_access_token(self.other.id)}
        self.assertEqual(self.web.get(path, headers=operator).status_code, 403)
        before = self.web.get(path, headers=self.web_headers)
        self.assertEqual(before.status_code, 200, before.text)
        initial = before.json()
        self.bind(); self.connect(armed=True)
        self.client.post('/api/v1/tasks', headers=self.headers, json={
            'id':'client-claim', 'deviceId':self.device.device_code, 'lane':1, 'deviceResult':'done'})
        result = self.command('deploy', steps=[{'action':'forward','value':30}])
        self.assertEqual(result.status_code, 202, result.text)
        identifier = result.json()['command_id']
        queued = self.web.get(path, headers=self.web_headers).json()
        self.assertEqual(queued['devices']['bound'], initial['devices']['bound'] + 1)
        self.assertEqual(queued['devices']['contacted'], initial['devices']['contacted'] + 1)
        self.assertEqual(queued['routes']['total'], initial['routes']['total'] + 1)
        self.assertEqual(queued['routes']['by_status'].get('completed', 0), initial['routes']['by_status'].get('completed', 0))
        self.assertEqual(queued['app_records']['task'], initial['app_records']['task'] + 1)
        self.exchange(self.status(armed=True), {'command_id':identifier, 'action':'deploy','status':'completed','reason':'arrived'})
        completed = self.web.get(path, headers=self.web_headers).json()
        self.assertEqual(completed['routes']['by_status']['completed'], initial['routes']['by_status'].get('completed', 0) + 1)
        # Clock expiry is derived even when an offline device never polls again.
        command = self.db.get(GatewayCommand, identifier)
        command.status = 'queued'; command.expires_at = gateway.utc() - timedelta(seconds=1)
        self.db.commit()
        expired = self.web.get(path, headers=self.web_headers).json()
        self.assertEqual(expired['routes']['by_status']['expired'], initial['routes']['by_status'].get('expired', 0) + 1)
        # Prior process contact and disabled devices cannot count as online.
        state = self.db.get(GatewayDevice, self.device.id)
        state.server_session = 'old-server-session'; self.db.commit()
        offline = self.web.get(path, headers=self.web_headers).json()
        self.assertEqual(offline['devices']['online'], initial['devices']['online'])

    def test_task_upload_idempotency_and_no_fake_snapshot(self):
        self.bind()
        packet = dict(id='task-one', deviceId=self.device.device_code, kind='fixed_distance', lane=2, deviceResult='done', verifyResult='pass', targetM=2)
        first = self.client.post('/api/v1/tasks', headers={**self.headers, 'Idempotency-Key': 'task-one'}, json=packet)
        self.assertEqual(first.status_code, 201, first.text)
        second = self.client.post('/api/v1/tasks', headers={**self.headers, 'Idempotency-Key': 'task-one'}, json=packet)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(self.client.post('/api/v1/tasks', headers={**self.headers, 'Idempotency-Key': 'task-one'}, json={**packet, 'lane': 3}).status_code, 409)
        self.assertEqual(len(self.client.get('/api/v1/tasks', headers=self.headers).json()['items']), 1)
        self.assertEqual(self.client.get('/api/v1/tasks', headers=self.other_headers).json()['items'], [])
        result = self.client.post('/api/v1/snapshots', headers=self.headers, json={'id':'no-camera','deviceId':self.device.device_code,'lane':2})
        self.assertEqual(result.status_code, 409)

    def test_refresh_rotation_logout_revokes_native_and_app_apis(self):
        result = self.client.post('/api/v1/auth/login', json={'username': self.user.username, 'password': self.password}).json()
        refresh = result['refresh_token']
        updated = self.client.post('/api/v1/auth/refresh', json={'refresh_token': refresh})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(self.client.post('/api/v1/auth/refresh', json={'refresh_token': refresh}).status_code, 401)
        headers = {'Authorization': 'Bearer ' + updated.json()['token']}
        self.assertEqual(self.client.post('/api/v1/auth/logout', headers=headers).status_code, 204)
        self.assertEqual(self.client.get('/api/v1/auth/profile', headers=headers).status_code, 401)
        self.assertEqual(self.web.get('/api/v1/devices', headers=headers).status_code, 401)

    def test_trace_contains_response_correlation_and_binding_code_without_auth_credentials(self):
        self.bind()
        self.headers = self.login(self.user)
        login_row = business_monitor.rows[-1]
        self.assertEqual((login_row['client_kind'], login_row['username'], login_row['user_id']), ('app', self.user.username, self.user.id))
        self.assertTrue(login_row['identity_verified'])
        reference = login_row['app_session_ref']
        status = self.client.get('/api/v1/device/status', params={'deviceId': self.device.device_code}, headers=self.headers)
        self.assertEqual(status.status_code, 200)
        status_row = business_monitor.rows[-1]
        self.assertEqual((status_row['device_code'], status_row['app_session_ref']), (self.device.device_code, reference))
        self.assertEqual(status_row['content'], '')
        self.connect()
        queued = self.command('ping').json()['command_id']
        self.exchange()
        rows = list(business_monitor.rows)
        matched = [row for row in rows if row.get('command_id') == queued]
        self.assertTrue(matched)
        self.assertTrue(all(row.get('trace_id') and row.get('response_content') for row in matched))
        self.assertEqual({row['client_kind'] for row in matched}, {'device', 'web'})
        batch = self.web.get('/api/v1/port-debug/messages?source=business&limit=500', headers=self.web_headers)
        self.assertEqual(batch.status_code, 200)
        delivered = next(row for row in batch.json()['messages'] if row['trace_id'] == status_row['trace_id'])
        self.assertEqual((delivered['username'], delivered['app_session_ref'], delivered['device_code']), (self.user.username, reference, self.device.device_code))
        rendered = json.dumps(rows)
        self.assertNotIn(self.password, rendered)
        self.assertNotIn(self.headers['Authorization'][7:], rendered)
        binding_rows = [row for row in batch.json()['messages'] if row['path'] == '/api/v1/devices/bind']
        self.assertTrue(binding_rows)
        self.assertEqual(json.loads(binding_rows[-1]['content'])['binding_code'], '123456')

    def test_malformed_firmware_json_returns_identity_and_never_html(self):
        for content in [b'{', b'\xff', b'{"status":NaN}', b'x'*6145]:
            response = self.client.post('/device/exchange', content=content, headers={'Content-Type':'application/json'})
            self.assertEqual(response.status_code, 400)
            self.assertIn('device_code', response.json())
            self.assertIn('device_type', response.json())

    def app_packet(self, **values):
        return self.client.post('/api/v1/device/command', headers=self.headers,
                                json={'device_code': self.device.device_code, **values})

    def test_new_app_contract_profile_version_optional_binding_credentials_and_unbind(self):
        version = self.client.get('/api/v1/app/version').json()
        self.assertIsInstance(version['latestVersion'], str)
        self.assertEqual((version['versionCode'], version['forceUpdate']), (1, False))
        self.assertEqual(self.client.post('/api/v1/auth/logout').status_code, 204)
        profile = self.client.get('/api/v1/auth/profile', headers=self.headers).json()
        self.assertEqual((profile['id'], profile['name'], profile['phone']), (f'u-{self.user.id}', self.user.username, None))
        result = self.client.post('/api/v1/devices/bind', headers=self.headers, json={
            'device_code': self.device.device_code, 'binding_code': '123456', 'device_type': 'triangle',
            'username': None, 'password': None})
        self.assertEqual(result.status_code, 201, result.text)
        self.connect()
        listing = self.client.get('/api/v1/devices', headers=self.headers).json()['devices']
        self.assertEqual(len(listing), 1)
        device = listing[0]
        self.assertEqual((device['bound'], device['online'], device['deviceType']), (True, True, 'cone'))
        self.assertEqual(device['role'], 'master')
        self.assertIsNone(device['batteryPercent'])
        self.assertGreater(device['lastSeenAt'], 10**12)
        detail = self.client.get('/api/v1/devices/' + self.device.device_code, headers=self.headers).json()
        self.assertGreater(detail['boundAt'], 10**12)
        self.assertTrue(detail['capabilities']['camera'])
        self.assertEqual(self.client.delete('/api/v1/devices/' + self.device.device_code + '/bind', headers=self.headers).status_code, 204)
        self.assertEqual(self.client.get('/api/v1/devices', headers=self.headers).json(), {'devices': []})

    def test_new_app_contract_empty_route_signed_turns_and_device_ack_state(self):
        self.bind(); self.connect(armed=True)
        started = self.app_packet(type='task_start', kind='fixed_distance', targetM=2, segments=[], lane=None, mode='auto', light=None)
        self.assertEqual(started.status_code, 200, started.text)
        self.assertTrue(started.json()['accepted'])
        self.assertEqual(started.json()['cmdId'], started.json()['commandId'])
        route = self.exchange(self.status(armed=True))['command']
        self.assertEqual(route['steps'], [{'action': 'forward', 'value': 200}])
        active = self.client.get('/api/v1/device/status', headers=self.headers, params={'device_code': self.device.device_code}).json()
        self.assertEqual(active['task']['state'], 'running')
        self.assertEqual(active['task']['segments'][0]['state'], 'pending')
        self.exchange(self.status(armed=False, deployment_state='deployed', deployment_id=route['command_id'], deployment_step=1, deployment_total=1),
                      {'command_id': route['command_id'], 'action': 'deploy', 'status': 'completed'})
        done = self.client.get('/api/v1/device/status', headers=self.headers, params={'device_code': self.device.device_code}).json()
        self.assertEqual((done['task']['state'], done['task']['segments'][0]['state']), ('done', 'done'))
        self.assertIsNone(done['gps'])
        self.assertEqual(done['odo']['speedMps'], 0)
        turned = self.app_packet(type='task_start', kind='fixed_distance', targetM=2, lane=0, mode='auto',
            segments=[{'action': 'fwd', 'value': 1}, {'action': 'turn', 'value': -90}, {'action': 'fwd', 'value': 1}])
        self.assertTrue(turned.json()['accepted'], turned.text)
        arm = self.exchange()['command']
        route = self.exchange(self.status(armed=True), {'command_id': arm['command_id'], 'action': 'arm', 'status': 'accepted'})['command']
        self.assertEqual(route['steps'], [{'action': 'forward', 'value': 100}, {'action': 'left', 'value': 90}, {'action': 'forward', 'value': 100}])

    def test_new_app_contract_manual_hold_aliases_and_safety_latch(self):
        self.bind(); self.connect(armed=True)
        armed = self.command('arm').json()['command_id']
        self.exchange(self.status(armed=True),{'command_id':armed,'action':'arm','status':'completed'})
        self.assertEqual(self.app_packet(type='move', dir='fwd').json()['accepted'], True)
        move = self.exchange(self.status(armed=True))['command']
        self.assertEqual((move['action'], move['duration_ms']), ('forward', 500))
        self.assertTrue(self.app_packet(type='manual_stop').json()['accepted'])
        stop = self.exchange()['command']
        self.exchange(self.status(), {'command_id': stop['command_id'], 'action': 'stop', 'status': 'completed'})
        self.assertTrue(self.app_packet(type='estop').json()['accepted'])
        disarm = self.exchange()['command']
        self.exchange(self.status(armed=True),{'command_id':armed,'action':'arm','status':'completed'})
        self.assertEqual(self.app_packet(type='move',dir='fwd').json()['reason'],'estop_locked')
        row = self.db.get(GatewayCommand, disarm['command_id'])
        row.expires_at = gateway.utc() - timedelta(seconds=1)
        self.db.commit()
        # Neither an expired downlink nor a forged firmware extension unlocks it.
        self.exchange(self.status(_cloud_app_estop_locked=False))
        self.assertEqual(self.app_packet(type='move', dir='back').json()['reason'], 'estop_locked')
        self.assertTrue(self.app_packet(type='resume').json()['accepted'])
        arm = self.exchange()['command']
        self.assertEqual(self.app_packet(type='move', dir='back').json()['reason'], 'estop_locked')
        self.exchange(self.status(armed=True), {'command_id': arm['command_id'], 'action': 'arm', 'status': 'accepted'})
        self.assertEqual(self.app_packet(type='resume').json()['reason'], 'not_locked')
        resumed = self.app_packet(type='move', dir='back')
        self.assertTrue(resumed.json()['accepted'], resumed.text)
        self.assertEqual(self.app_packet(type='light', mode='blink').json()['reason'], 'unsupported_light_mode')

    def test_new_app_contract_segment_confirmation_never_cancels_for_manual_stop(self):
        self.bind(); self.connect(armed=True)
        result = self.app_packet(type='task_start', kind='fixed_distance', mode='segment_confirm', targetM=2, lane=None,
            segments=[{'action':'fwd','value':1}, {'action':'fwd','value':1}])
        self.assertTrue(result.json()['accepted'], result.text)
        first = self.exchange(self.status(armed=True))['command']
        self.assertEqual(self.app_packet(type='manual_stop').json()['reason'], 'unsupported_manual_pause')
        self.assertEqual(self.app_packet(type='odo_reset').json()['reason'], 'busy')
        self.exchange(self.status(armed=False, deployment_state='deployed', deployment_id=first['command_id']),
                      {'command_id':first['command_id'], 'action':'deploy','status':'completed'})
        status = self.client.get('/api/v1/device/status', headers=self.headers, params={'device_code':self.device.device_code}).json()
        self.assertEqual([segment['state'] for segment in status['task']['segments']], ['done','waiting_confirm'])
        self.assertEqual(self.app_packet(type='move',dir='fwd').json()['reason'],'unsupported_manual_pause')
        self.assertIsNone(self.exchange()['command'])
        self.assertTrue(self.app_packet(type='segment_confirm').json()['accepted'])
        arm = self.exchange()['command']
        second = self.exchange(self.status(armed=True), {'command_id':arm['command_id'],'action':'arm','status':'accepted'})['command']
        self.assertEqual(second['steps'], [{'action':'forward','value':100}])

    def test_new_app_contract_task_record_pagination_filters_detail_and_idempotency(self):
        self.bind()
        base = dict(device_code=self.device.device_code, kind='fixed_distance', mode='auto', name=None, lane=0,
                    segments=[], targetM=2, traveledM=2, deviceResult='done', deviceResultNote=None,
                    verifyResult='pass', verifyNote=None, abnormalNote=None)
        ids = []
        for i in range(3):
            data = {**base, 'id':f'app-{i}', 'startedAt':1760083200000+i*1000, 'finishedAt':1760083200500+i*1000}
            uploaded = self.client.post('/api/v1/tasks', headers=self.headers, json=data)
            self.assertEqual(uploaded.status_code, 201, uploaded.text)
            ids.append(uploaded.json()['id'])
            retry = self.client.post('/api/v1/tasks', headers=self.headers, json=data)
            self.assertEqual((retry.status_code, retry.json()['id']), (200, ids[-1]))
        page = self.client.get('/api/v1/tasks', headers=self.headers, params={'page':2,'size':1,'device_code':self.device.device_code}).json()
        self.assertEqual((page['total'], page['page'], page['size'], page['items'][0]['clientId']), (3,2,1,'app-1'))
        self.assertIsNone(page['items'][0]['lane'])
        filtered = self.client.get('/api/v1/tasks', headers=self.headers, params={'from':1760083201000,'to':1760083201500}).json()
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(self.client.get('/api/v1/tasks/'+ids[0], headers=self.headers).json()['id'], ids[0])
        self.assertEqual(self.client.get('/api/v1/tasks/'+ids[0], headers=self.other_headers).status_code, 404)
        self.assertEqual(self.client.post('/api/v1/tasks', headers=self.headers, json={**base,'startedAt':'bad'}).status_code, 400)

    def test_new_app_contract_user_completion_waits_for_physical_stop_ack(self):
        self.bind(); self.connect(armed=True)
        self.assertTrue(self.app_packet(type='task_start',kind='fixed_distance',targetM=1,segments=[],lane=None).json()['accepted'])
        route = self.exchange(self.status(armed=True))['command']
        self.exchange(self.status(armed=True,moving=True,deployment_state='deploying',deployment_id=route['command_id'],deployment_step=1,deployment_total=1),
                      {'command_id':route['command_id'],'action':'deploy','status':'accepted'})
        result = self.app_packet(type='task_complete')
        self.assertTrue(result.json()['accepted'],result.text)
        status = lambda: self.client.get('/api/v1/device/status',headers=self.headers,params={'device_code':self.device.device_code}).json()['task']
        self.assertNotEqual(status()['state'],'done')
        stop = self.exchange()['command']
        self.assertEqual(stop['action'],'stop')
        self.exchange(self.status(),{'command_id':stop['command_id'],'action':'stop','status':'completed'})
        self.assertEqual((status()['state'],status()['resultNote']),('done','user_confirmed'))
        self.assertNotEqual(self.db.get(GatewayCommand,route['command_id']).status,'completed')

    def test_new_app_contract_move_arms_then_moves_and_replay_or_release_cannot_restart(self):
        self.bind(); self.connect()
        packet = dict(type='move',dir='fwd',client_id='c'*32,request_seq=1)
        first = self.app_packet(**packet)
        self.assertTrue(first.json()['accepted'],first.text)
        arm = self.exchange()['command']
        self.assertEqual(arm['action'],'arm')
        refreshed = self.app_packet(**{**packet,'request_seq':2,'dir':'back'})
        self.assertEqual(refreshed.json()['cmdId'], first.json()['cmdId'])
        self.assertEqual(self.app_packet(**packet).json()['reason'],'stale_operator_request')
        motion = self.exchange(self.status(armed=True),{'command_id':arm['command_id'],'action':'arm','status':'accepted'})['command']
        self.assertEqual((motion['action'],motion['duration_ms']),('backward',500))
        self.assertTrue(self.app_packet(type='manual_stop').json()['accepted'])
        stop = self.exchange()['command']
        self.assertEqual(stop['action'],'stop')
        self.exchange(self.status(),{'command_id':stop['command_id'],'action':'stop','status':'completed'})
        next_move = self.app_packet(type='move',dir='left')
        self.assertTrue(next_move.json()['accepted'])
        old_arm = self.exchange()['command']
        self.app_packet(type='manual_stop')
        late = self.exchange(self.status(armed=True),{'command_id':old_arm['command_id'],'action':'arm','status':'accepted'})['command']
        self.assertEqual(late['action'],'stop')

    def test_new_app_contract_manual_task_survives_key_release_but_stops_after_history_window(self):
        self.bind(); self.connect()
        started = self.app_packet(type='task_start',kind='manual',lane=None,mode='auto',light=None,segments=[],targetM=0)
        self.assertTrue(started.json()['accepted'],started.text)
        arm = self.exchange()['command']
        self.exchange(self.status(armed=True),{'command_id':arm['command_id'],'action':'arm','status':'accepted'})
        for _ in range(31):
            self.assertTrue(self.app_packet(type='move',dir='fwd').json()['accepted'])
        status = lambda: self.client.get('/api/v1/device/status',headers=self.headers,params={'device_code':self.device.device_code}).json()
        self.assertEqual((status()['task']['kind'],status()['task']['state'],status()['mode']),('manual','running','manual'))
        self.assertTrue(self.app_packet(type='manual_stop').json()['accepted'])
        stop = self.exchange(self.status(armed=True))['command']
        self.exchange(self.status(armed=True),{'command_id':stop['command_id'],'action':'stop','status':'completed'})
        self.assertEqual(status()['task']['state'],'running')
        self.assertTrue(self.app_packet(type='task_complete').json()['accepted'])
        stop = self.exchange(self.status(armed=True))['command']
        self.exchange(self.status(armed=True),{'command_id':stop['command_id'],'action':'stop','status':'completed'})
        self.assertEqual((status()['task']['state'],status()['task']['resultNote']),('done','user_confirmed'))

    def test_new_app_contract_snapshot_gcj_coordinates_nullable_lane_and_warning_review(self):
        self.bind(); self.connect()
        jpeg = (Path(__file__).parent/'fixtures/business-chain.jpg').read_bytes()
        result = self.client.post('/api/v1/snapshots', headers=self.headers,
            data={'id':'new-snap','device_code':self.device.device_code,'lane':'0', 'capturedAt':'1760083200000',
                  'lat':'30.5','lng':'104.1','taskName':'','note':'','eventLabel':'现场抓拍'},
            files={'image':('snapshot.jpg',jpeg,'image/jpeg')})
        self.assertEqual(result.status_code, 201, result.text)
        data = result.json()
        self.assertTrue(data['id'].startswith('snap-'))
        self.assertFalse(data['placeholder'])
        self.assertIsNotNone(data['riskId'])
        listing = self.client.get('/api/v1/snapshots', headers=self.headers).json()
        self.assertEqual((listing['total'], listing['items'][0]['hasImage'], listing['items'][0]['lane']), (1,True,None))
        risks = self.client.get('/api/v1/risks', headers=self.headers, params={'lat':30.5,'lng':104.1,'radiusKm':.1}).json()['risks']
        risk = next(item for item in risks if item['id'] == data['riskId'])
        self.assertAlmostEqual(risk['lat'], 30.5, places=7)
        self.assertAlmostEqual(risk['lng'], 104.1, places=7)
        self.assertTrue(risk['hasPhoto'])
        self.assertTrue(risk['photoUrls'][0].startswith('http://testserver/'))
        warning = self.client.post('/api/v1/warnings', headers=self.headers, json={'snapshotId':data['id'], 'title':'现场作业', 'eventLabel':'现场抓拍','lane':None})
        self.assertEqual(warning.status_code, 201, warning.text)
        self.assertEqual((warning.json()['status'],warning.json()['channels'],warning.json()['publishedAt']), ('pending',[],0))
        evidence = self.web.get('/api/v1/events/'+warning.json()['riskId']+'/evidence',headers=self.web_headers)
        self.assertEqual(evidence.status_code,200,evidence.text)
        self.assertEqual(evidence.json()['items'][0]['sha256'],hashlib.sha256(jpeg).hexdigest())
        foreign = self.client.post('/api/v1/warnings', headers=self.other_headers, json={'snapshotId':data['id'],'title':'伪造','eventLabel':'现场抓拍'})
        self.assertEqual(foreign.status_code, 404)

    def test_new_app_contract_query_video_token_owner_revocation_and_trace_redaction(self):
        from app.api.gateway import video_response
        self.bind(); self.connect()
        gateway.video_mode(self.db,self.user,self.device.device_code,True)
        jpeg = b'\xff\xd8query-video-fixture\xff\xd9'
        gateway.frames.publish(self.device.id,'e'*32,jpeg,hashlib.sha256(jpeg).hexdigest(),{})
        params = dict(device_code=self.device.device_code,token=self.headers['Authorization'][7:])
        image = self.client.get('/api/v1/device/video/snapshot.jpg', params=params)
        self.assertEqual((image.status_code,image.content), (200,jpeg))
        self.assertEqual(self.client.get('/api/v1/device/video/snapshot.jpg',params={**params,'token':self.other_headers['Authorization'][7:]}).status_code,403)
        self.assertEqual(self.client.get('/api/v1/device/video/snapshot.jpg',params={**params,'token':self.web_headers['Authorization'][7:]}).status_code,401)
        self.assertEqual(self.client.get('/api/v1/devices',params={'token':params['token']}).status_code,401)
        async def disconnected(): return False
        request=SimpleNamespace(headers={},cookies={},url=SimpleNamespace(path='/api/v1/device/video/stream'),query_params=params,is_disconnected=disconnected)
        response=video_response(self.device,request,self.db)
        async def run():
            self.assertIn(jpeg,await anext(response.body_iterator))
            self.assertEqual(self.client.post('/api/v1/auth/logout',headers=self.headers).status_code,204)
            self.assertEqual(await anext(response.body_iterator),b'--cone-video--\r\n')
        with patch('app.api.gateway.get_session_factory',return_value=lambda:self.db):
            asyncio.run(run())
        self.assertEqual(self.client.get('/api/v1/device/video/snapshot.jpg',params=params).status_code,401)
        self.assertNotIn(params['token'],json.dumps(list(business_monitor.rows)))

    def test_new_app_contract_stale_camera_frame_never_appears_as_current_snapshot(self):
        self.bind(); self.connect()
        gateway.frames.publish(self.device.id,'e'*32,b'\xff\xd8old\xff\xd9','0'*64,{},source_age_ms=11000)
        image = self.client.get('/api/v1/device/video/snapshot.jpg',headers=self.headers,params={'device_code':self.device.device_code})
        self.assertEqual((image.status_code,image.json()['error']['code']),(409,'camera_frame_unavailable'))
        snapshot = self.client.post('/api/v1/snapshots',headers=self.headers,json={'id':'old-frame','device_code':self.device.device_code,'lane':0})
        self.assertEqual(snapshot.status_code,409)

    def test_new_app_contract_recovery_refuses_old_route_after_manual_displacement(self):
        self.bind(); self.connect(armed=True)
        self.assertTrue(self.app_packet(type='task_start',kind='fixed_distance',targetM=1,segments=[],lane=1).json()['accepted'])
        route = self.exchange(self.status(armed=True))['command']
        self.exchange(self.status(armed=True,deployment_state='deployed',deployment_id=route['command_id']),
                      {'command_id':route['command_id'],'action':'deploy','status':'completed'})
        self.assertTrue(self.app_packet(type='move',dir='fwd').json()['accepted'])
        move = self.exchange(self.status(armed=True))['command']
        self.exchange(self.status(armed=True),{'command_id':move['command_id'],'action':'forward','status':'completed'})
        rejected = self.app_packet(type='recover').json()
        self.assertEqual((rejected['accepted'],rejected['reason']),(False,'recovery_route_required'))

    def prepare_cooperation(self, *, slave_online=True):
        self.bind()
        self.slave = Device(device_code='SLAVE-' + secrets.token_hex(6), device_type='slave_cone', name='隔离从桶夹具', enabled=True)
        from app.services.binding_secrets import configure
        configure(self.slave, '654321')
        self.db.add(self.slave); self.db.flush(); self.db.add(DeviceStatus(device_id=self.slave.id)); self.db.commit()
        self.coop_status = self.status(cooperation_capable=True, pause_capable=True, event_replay_capable=True,
            task_revision=0, task_phase='deployment', task_paused=False, quarantined=False,
            slaves=[dict(device_code=self.slave.device_code, device_type='slave_cone', online=slave_online,
                boot_id='12345678' if slave_online else None, task_id='', task_revision=0,
                task_state='idle' if slave_online else 'unknown', armed=False, moving=False, quarantined=False,
                e1=0, e2=0, step=0, total=0)])
        self.event_seq = 0
        self.exchange(self.coop_status, events=[], event_base=0)
        self.exchange(self.coop_status, events=[], event_base=0)

    def prepare_distance_cooperation(self):
        self.prepare_cooperation()
        self.coop_status.update(distance_cooperation_capable=True,distance_cooperation={'state':'idle','command_id':'','slave_task_id':''})
        self.coop_poll()

    def r8_running(self, **deployment_values):
        self.prepare_distance_cooperation()
        self.coop_status['slaves'][0].update(intervention_capable=True,task_revision=7,manual_active=False)
        self.coop_poll(manual_intervention_capable=True)
        identity=self.app_deployment(**deployment_values)
        path=f'/api/v1/deployments/{identity}'
        started=self.client.post(path+'/start',headers=self.headers,json={'commandId':'r8-start','confirmed':True,
            'precheck':{'startLineConfirmed':True,'orderConfirmed':True,'safetyConfirmed':True}})
        self.assertEqual(started.status_code,202,started.text)
        parent=self.coop_poll()['command']
        self.coop_status['distance_cooperation']={'state':'leader_running','command_id':parent['command_id'],
            'slave_task_id':parent['slave_task_id'],'leader_travelled_cm':10,'pause_ready':False,'manual_active':False,'manual_used':False}
        self.coop_poll(parent,status='accepted',armed=True,moving=True,deployment_state='deploying',deployment_id=parent['command_id'],task_revision=parent['task_revision'],deployment_step=1,step_progress_percent=0)
        return path,parent

    def r8_paused(self, **deployment_values):
        path,parent=self.r8_running(**deployment_values)
        response=self.client.post(path+'/pause',headers=self.headers,json={'commandId':'r8-pause'})
        self.assertEqual(response.status_code,202,response.text)
        self.assertEqual(response.json()['state'],'pausing')
        pause=self.coop_poll()['command']
        self.assertEqual((pause['action'],pause['task_id'],pause['task_revision']),('pause',parent['command_id'],parent['task_revision']))
        self.coop_status['distance_cooperation'].update(state='pausing')
        self.coop_poll(pause,status='accepted',moving=False,deployment_state='paused')
        self.coop_status['distance_cooperation'].update(state='paused',pause_ready=True)
        self.coop_status['slaves'][0].update(task_state='paused',cooperation_paused=True)
        self.coop_poll(pause)
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'paused')
        return path,parent

    def r8_manual(self,path,seq=1,sid='manual-r8',code=None,direction='fwd',action='move'):
        return self.client.post(path+'/manual/'+action,headers=self.headers,json={'commandId':sid+'-'+str(seq),
            'sessionId':sid,'seq':seq,'device_code':code or self.slave.device_code,
            'device_type':'slave_cone' if (code or self.slave.device_code)!=self.device.device_code else 'master_cone','dir':direction})

    def test_r8_pause_slave_jog_parent_revision_explicit_resume_and_frozen_distance(self):
        path,parent=self.r8_paused()
        self.assertNotEqual(parent['task_revision'],parent['slave_task_revision'])
        before=self.client.get(path,headers=self.headers).json()
        self.assertTrue(before['capabilities']['manual'])
        moved=self.r8_manual(path)
        self.assertEqual(moved.status_code,202,moved.text)
        jog=self.coop_poll()['command']
        self.assertEqual((jog['action'],jog['direction'],jog['duration_ms']),('jog','forward',200))
        self.assertEqual((jog['task_id'],jog['task_revision'],jog['target_boot_id']),
            (parent['command_id'],parent['task_revision'],'12345678'))
        self.assertEqual(jog['target_device_code'],self.slave.device_code)
        self.coop_status['distance_cooperation'].update(manual_active=True,manual_used=True)
        self.coop_status['slaves'][0].update(manual_active=True,moving=True,e1=5000)
        self.coop_poll(jog,status='accepted')
        self.assertEqual(self.r8_manual(path,seq=2).status_code,202)
        self.assertIsNone(self.coop_poll()['command'])
        self.coop_status['distance_cooperation']['manual_active']=False
        self.coop_status['slaves'][0].update(manual_active=False,moving=False)
        self.assertEqual(self.r8_manual(path,seq=3,action='stop').status_code,202)
        stop=self.coop_poll()['command']
        self.assertEqual((stop['action'],stop['direction']),('jog','stop'))
        self.coop_poll(stop)
        state=self.client.get(path,headers=self.headers).json()
        self.assertEqual(state['devices'][0]['traveledM'],before['devices'][0]['traveledM'])
        self.assertNotIn('pos',state['devices'][0]);self.assertNotIn('headingDeg',state['devices'][0])
        missing=self.client.post(path+'/resume',headers=self.headers,json={'commandId':'resume-no-position','confirmed':True})
        self.assertEqual((missing.status_code,missing.json()['error']['code']),(409,'confirm_position_before_resume'))
        resumed=self.client.post(path+'/resume',headers=self.headers,json={'commandId':'resume-ok','confirmed':True,'position_confirmed':True})
        self.assertEqual(resumed.status_code,202,resumed.text)
        self.assertEqual(resumed.json()['state'],'resuming')
        blocked=self.command('jog',task_id=parent['command_id'],target_device_code=self.slave.device_code,direction='forward',duration_ms=200)
        self.assertEqual((blocked.status_code,blocked.json()['error']['code']),(409,'wait_for_group_paused'))
        resume=self.coop_poll()['command']
        self.assertEqual((resume['action'],resume['task_id'],resume['position_confirmed']),('resume',parent['command_id'],True))
        self.coop_status['distance_cooperation'].update(state='resuming',pause_ready=False)
        self.coop_poll(resume,status='accepted')
        self.coop_status['distance_cooperation'].update(state='leader_running',manual_used=False)
        self.coop_poll(resume,moving=True,deployment_state='deploying')
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'running')
        self.assertEqual(self.db.get(GatewayCommand,parent['command_id']).status,'accepted')

    def test_r8_manual_session_ordering_and_one_inflight_pulse(self):
        path,parent=self.r8_paused()
        self.assertEqual(self.r8_manual(path,seq=2).status_code,202)
        self.assertTrue(self.r8_manual(path,seq=1).json()['ignored'])
        jog=self.coop_poll()['command']
        for seq in range(3,8):self.assertEqual(self.r8_manual(path,seq=seq).status_code,202)
        active=list(self.db.scalars(select(GatewayCommand).where(GatewayCommand.device_id==self.device.id,GatewayCommand.action=='jog')))
        self.assertEqual(len(active),1)
        busy=self.r8_manual(path,seq=1,sid='other-device',code=self.device.device_code)
        self.assertEqual((busy.status_code,busy.json()['error']['code']),(409,'manual_busy'))
        self.assertEqual(self.r8_manual(path,seq=1,sid='new-session').status_code,202)
        self.assertTrue(self.r8_manual(path,seq=8,action='stop').json()['ignored'])
        self.assertTrue(self.r8_manual(path,seq=9).json()['ignored'])
        stop=self.coop_poll()['command'];self.assertEqual(stop['direction'],'stop')
        self.coop_poll(stop)
        second=self.coop_poll()['command']
        if second is not None:self.assertEqual(second['direction'],'forward')
        self.assertTrue(self.r8_manual(path,seq=1,sid='stop-first',action='stop').json()['ignored'])
        self.assertTrue(self.r8_manual(path,seq=2,sid='stop-first').json()['ignored'])
        status=self.web.get(f'/api/v1/gateway/devices/{self.device.device_code}',headers=self.web_headers)
        if status.status_code==200:
            self.assertNotIn('_manual',status.json()['cooperation'])
            self.assertNotIn('_manual_sessions',status.json()['cooperation'])

    def test_r8_permission_timeout_cancels_unsent_and_delivered_pulses(self):
        from app.models import CooperationPlan
        from app.services.intervention import tick
        path,parent=self.r8_paused()
        self.r8_manual(path)
        plan=self.db.get(CooperationPlan,path.rsplit('/',1)[1])
        state=self.db.get(GatewayDevice,self.device.id)
        data=json.loads(json.dumps(plan.data));data['_manual']['deadline']=gateway.utc().timestamp()-1;plan.data=data
        tick(self.db,plan,self.device,state);self.db.commit()
        self.assertIsNone(self.coop_poll()['command'])
        self.assertFalse(plan.data['_manual']['active'])
        self.assertEqual(plan.data['manual_history'][-1]['type'],'manual_timeout')
        self.assertTrue(self.r8_manual(path,seq=2).json()['ignored'])
        self.r8_manual(path,sid='delivered')
        pulse=self.coop_poll()['command'];self.assertEqual(pulse['action'],'jog')
        data=json.loads(json.dumps(plan.data));data['_manual']['deadline']=gateway.utc().timestamp()-1;plan.data=data
        tick(self.db,plan,self.device,state);self.db.commit()
        stop=self.coop_poll()['command']
        self.assertEqual((stop['action'],stop['direction'],stop['task_id']),('jog','stop',parent['command_id']))

    def test_r8_web_jog_validation_stop_keeps_group_and_both_firmware_required(self):
        path,parent=self.r8_paused()
        packet={'action':'jog','task_id':parent['command_id'],'target_device_code':self.slave.device_code,
            'direction':'left','client_id':'b'*32,'request_seq':1}
        url=f'/api/v1/gateway/devices/{self.device.device_code}/command'
        for value in (99,501):
            self.assertEqual(self.web.post(url,headers=self.web_headers,json={**packet,'duration_ms':value}).status_code,422)
        bad=self.web.post(url,headers=self.web_headers,json={**packet,'task_id':parent['slave_task_id']})
        self.assertEqual(bad.json()['error']['code'],'intervention_task_mismatch')
        okay=self.web.post(url,headers=self.web_headers,json=packet)
        self.assertEqual(okay.status_code,202,okay.text)
        pulse=self.coop_poll()['command']
        second=self.web.post(url,headers=self.web_headers,json={**packet,'request_seq':2})
        self.assertEqual(second.json()['error']['code'],'command_in_flight')
        stopped=self.web.post(url,headers=self.web_headers,json={**packet,'direction':'stop','request_seq':3})
        self.assertEqual(stopped.status_code,202,stopped.text)
        stop=self.coop_poll()['command'];self.assertEqual(stop['direction'],'stop')
        self.coop_poll(stop)
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'paused')
        self.assertEqual(self.db.get(GatewayCommand,parent['command_id']).status,'accepted')
        self.coop_status['slaves'][0]['intervention_capable']=False;self.coop_poll()
        unavailable=self.r8_manual(path,sid='old-slave')
        self.assertEqual(unavailable.json()['error']['code'],'manual_control_not_supported')
        self.assertFalse(self.client.get(path,headers=self.headers).json()['capabilities']['manual'])

    def test_r8_jog_rejected_preserves_paused_parent_and_estop_cancels_all(self):
        path,parent=self.r8_paused()
        self.r8_manual(path)
        jog=self.coop_poll()['command']
        self.coop_poll(jog,status='rejected',reason='another_jog_active')
        state=self.client.get(path,headers=self.headers).json()
        self.assertEqual(state['state'],'paused')
        self.assertEqual(state['interventionError'],'another_jog_active')
        self.assertFalse(state['manualActive'])
        self.assertEqual(self.db.get(GatewayCommand,parent['command_id']).status,'accepted')
        self.r8_manual(path,sid='next-jog')
        aborted=self.client.post(path+'/abort',headers=self.headers,json={'commandId':'abort-r8'})
        self.assertEqual(aborted.status_code,202,aborted.text)
        stop=self.coop_poll()['command'];self.assertEqual(stop['action'],'disarm')
        self.assertEqual(self.db.get(GatewayCommand,parent['command_id']).status,'cancelled')
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'aborted')

    def test_r8_pause_before_dispatch_fences_parent_until_explicit_resume(self):
        self.prepare_distance_cooperation()
        self.coop_status['slaves'][0]['intervention_capable']=True
        self.coop_poll(manual_intervention_capable=True)
        identity=self.app_deployment();path=f'/api/v1/deployments/{identity}'
        start=self.client.post(path+'/start',headers=self.headers,json={'commandId':'r8-start-pending','confirmed':True,
            'precheck':{'startLineConfirmed':True,'orderConfirmed':True,'safetyConfirmed':True}})
        self.assertEqual(start.status_code,202,start.text)
        paused=self.client.post(path+'/pause',headers=self.headers,json={'commandId':'pause-startup'})
        self.assertEqual(paused.status_code,202,paused.text)
        self.assertIsNone(self.coop_poll()['command'])
        resume=self.client.post(path+'/resume',headers=self.headers,json={'commandId':'resume-startup','confirmed':True})
        self.assertEqual(resume.status_code,202,resume.text)
        parent=self.coop_poll()['command'];self.assertEqual(parent['action'],'distance_deploy')
        self.assertEqual(parent['command_id'],start.json()['commandId'])

    def test_r8_watchdog_expires_without_followup_http_and_next_pulse_waits_for_receipt(self):
        from contextlib import nullcontext
        from app.models import CooperationPlan
        from app.services.intervention import watchdog_once
        path,parent=self.r8_paused()
        self.r8_manual(path,code=self.device.device_code)
        first=self.coop_poll()['command']
        self.assertEqual(first['target_device_code'],self.device.device_code)
        self.coop_status['distance_cooperation'].update(manual_active=True,manual_used=True)
        self.coop_poll(first,status='accepted',moving=True)
        self.assertTrue(self.client.get(path,headers=self.headers).json()['devices'][0]['manualMotionActive'])
        self.coop_status['distance_cooperation']['manual_active']=False
        self.r8_manual(path,seq=2,code=self.device.device_code)
        second=self.coop_poll(first,moving=False)['command']
        self.assertIsNotNone(second)
        self.assertNotEqual(first['command_id'],second['command_id'])
        plan=self.db.get(CooperationPlan,path.rsplit('/',1)[1])
        data=json.loads(json.dumps(plan.data));data['_manual']['deadline']=gateway.utc().timestamp()-1;plan.data=data
        self.db.commit()
        # Run the actual periodic worker's DB operation against rollback fixtures.
        with patch('app.db.session.get_session_factory',return_value=lambda:nullcontext(self.db)):
            watchdog_once()
        self.assertFalse(plan.data['_manual']['active'])
        self.assertEqual(plan.data['manual_history'][-1]['type'],'manual_timeout')
        stop=self.coop_poll()['command']
        self.assertEqual((stop['action'],stop['direction']),('jog','stop'))
        self.coop_poll(stop)
        replay=self.r8_manual(path,seq=3,code=self.device.device_code)
        self.assertTrue(replay.json()['ignored'])

    def test_multi_turn_distance_route_echo_delivery_progress_and_turn_audit(self):
        self.prepare_distance_cooperation()
        packet={**self.deployment_payload(),'L':6,'d':2,'turns':[{'dir':'LEFT','atM':2},{'dir':'right','atM':4}]}
        created=self.client.post('/api/v1/deployments',headers=self.headers,json=packet)
        self.assertEqual(created.status_code,201,created.text)
        identity=created.json()['deploymentId'];path='/api/v1/deployments/'+identity
        expected=[{'dir':'left','atM':2.0,'deg':90.0},{'dir':'right','atM':4.0,'deg':90.0}]
        self.assertEqual(created.json()['params']['turns'],expected)
        self.assertIsNone(created.json()['params']['turn'])
        self.assertEqual([m['targetM'] for m in created.json()['devices']],[6,4])
        started=self.client.post(path+'/start',headers=self.headers,json={'commandId':'turn-start','confirmed':True,
            'precheck':{'startLineConfirmed':True,'orderConfirmed':True,'safetyConfirmed':True}})
        self.assertEqual(started.status_code,202,started.text)
        command=self.coop_poll()['command']
        root_steps=[{'action':'forward','value':200},{'action':'left','value':90},{'action':'forward','value':200},
                    {'action':'right','value':90},{'action':'forward','value':200}]
        self.assertEqual(command['steps'],root_steps)
        self.assertEqual(command['slave_steps'],root_steps[:3])
        trace=self.web.get('/api/v1/port-debug/messages?source=business&limit=500',headers=self.web_headers)
        self.assertEqual(trace.status_code,200,trace.text)
        app_row=next(row for row in trace.json()['messages'] if row.get('path')=='/api/v1/deployments' and row.get('method')=='POST')
        self.assertEqual(json.loads(app_row['content'])['turns'],packet['turns'])
        self.assertEqual(json.loads(app_row['response_content'])['params']['turns'],expected)
        wire_row=next(row for row in trace.json()['messages'] if row.get('command_id')==command['command_id'] and row.get('path')=='/device/exchange')
        self.assertEqual(json.loads(wire_row['response_content'])['command']['steps'],root_steps)
        self.coop_status['distance_cooperation']={'state':'both_running','command_id':command['command_id'],
            'slave_task_id':command['slave_task_id'],'leader_travelled_cm':450,'follower_triggered':True}
        self.coop_status['slaves'][0].update(task_id=command['slave_task_id'],task_revision=command['slave_task_revision'],
            task_state='deploying',step=2,total=3,step_progress_percent=50,armed=True,moving=True)
        self.coop_poll(command,status='accepted',armed=True,moving=True,deployment_state='deploying',
            deployment_id=command['command_id'],task_revision=command['task_revision'],deployment_step=5,step_progress_percent=25)
        for _ in range(2):self.coop_poll()
        current=self.client.get(path,headers=self.headers).json()
        self.assertEqual([m['traveledM'] for m in current['devices']],[4.5,2])
        self.assertEqual([m['nextTurnIndex'] for m in current['devices']],[2,0])
        turns=[row for row in current['chain']['steps'] if row['type']=='turn']
        self.assertEqual([(row['turnIndex'],row['headingDeg']) for row in turns],[(1,270),(2,0)])
        self.assertTrue(all(type(row['seq']) is int for row in turns))
        self.assertEqual(len({row['traceId'] for row in turns}),2)
        self.assertEqual(current['params']['turns'],expected)
        detail=self.web.get(f'/api/v1/gateway/devices/{self.device.device_code}',headers=self.web_headers).json()
        self.assertEqual(detail['cooperation']['metadata']['turns'],expected)
        self.assertEqual(detail['cooperation']['nodes'][0]['steps'],root_steps)
        self.coop_status['slaves'][0].update(step=3,step_progress_percent=50)
        self.coop_poll()
        self.assertEqual(self.client.get(path,headers=self.headers).json()['devices'][1]['traveledM'],3)
        master={**command,'action':'deploy'}
        self.coop_status['distance_cooperation']['leader_travelled_cm']=600
        self.coop_poll(master,armed=False,moving=False,deployment_state='deployed',deployment_step=5,step_progress_percent=100)
        child={**command,'command_id':command['slave_task_id'],'action':'deploy','target_device_code':self.slave.device_code,'task_revision':command['slave_task_revision']}
        self.coop_status['slaves'][0].update(task_state='deployed',moving=False,armed=False,step=3,step_progress_percent=100)
        self.coop_poll(child)
        self.coop_status['distance_cooperation']['state']='completed'
        self.coop_poll(command)
        final=self.client.get(path,headers=self.headers).json()
        self.assertEqual(final['state'],'pending_verify')
        self.assertTrue(all(m['arrived'] for m in final['devices']))
        self.assertEqual([(m['pos'],m['headingDeg']) for m in final['devices']], [({'x':-2,'y':4},0),({'x':-2,'y':2},270)])
        self.assertTrue(all(m['poseMeasured'] is False for m in final['devices']))
        self.assertEqual(len([row for row in final['chain']['steps'] if row['type']=='turn']),3)

    def test_turn_alias_idempotency_and_legacy_straight_metadata(self):
        from app.models import CooperationPlan
        self.prepare_cooperation()
        packet={**self.deployment_payload(),'turn':{'dir':'LEFT','atM':.2}}
        result=self.client.post('/api/v1/deployments',headers=self.headers,json=packet)
        self.assertEqual(result.status_code,201,result.text)
        normalized={'dir':'left','atM':.2,'deg':90.0}
        self.assertEqual(result.json()['params']['turn'],normalized)
        self.assertEqual(result.json()['params']['turns'],[normalized])
        canonical={**packet,'turns':[normalized]};canonical.pop('turn')
        repeated=self.client.post('/api/v1/deployments',headers=self.headers,json=canonical)
        self.assertEqual(repeated.status_code,201,repeated.text)
        self.assertEqual(repeated.json()['deploymentId'],result.json()['deploymentId'])
        conflict=self.client.post('/api/v1/deployments',headers=self.headers,json={**canonical,'turns':[{'dir':'right','atM':.2}]})
        self.assertEqual(conflict.json()['error']['code'],'idempotency_conflict')
        self.client.delete('/api/v1/deployments/'+result.json()['deploymentId'],headers=self.headers)
        plain={**self.deployment_payload(),'clientRequestId':'legacy-straight-turns'}
        ready=self.client.post('/api/v1/deployments',headers=self.headers,json=plain)
        self.assertEqual(ready.status_code,201,ready.text)
        plan=self.db.get(CooperationPlan,ready.json()['deploymentId'])
        data=json.loads(json.dumps(plan.data));data['metadata'].pop('turns');data['metadata'].pop('turn');plan.data=data;self.db.commit()
        again=self.client.post('/api/v1/deployments',headers=self.headers,json=plain)
        self.assertEqual(again.status_code,201,again.text)
        self.assertEqual(again.json()['deploymentId'],ready.json()['deploymentId'])
        self.assertEqual((again.json()['params']['turns'],again.json()['params']['turn']),([],None))

    def test_invalid_turns_and_firmware_budget_never_create_a_partial_plan(self):
        from app.models import CooperationPlan
        self.prepare_distance_cooperation()
        packet=self.deployment_payload()
        cases=[{'turns':{}},{'turns':[None]},{'turns':[{'dir':'back','atM':.1}]},
            {'turns':[{'dir':'left','atM':True}]},{'turns':[{'dir':'left','atM':.15}]},
            {'turns':[{'dir':'left','atM':.6}]},{'turns':[{'dir':'left','atM':.1,'deg':45}]},
            {'turns':[{'dir':'left','atM':.3},{'dir':'right','atM':.2}]},
            {'turns':[{'dir':'left','atM':.2},{'dir':'right','atM':.2}]},
            {'turns':[{'dir':'left','atM':.2}],'turn':{'dir':'right','atM':.3}},
            {'L':1,'turns':[{'dir':'left','atM':i/10} for i in range(1,7)]}]
        for value in cases:
            with self.subTest(value=value):
                response=self.client.post('/api/v1/deployments',headers=self.headers,json={**packet,**value})
                self.assertEqual((response.status_code,response.json()['error']['code']),(400,'invalid_turn'))
        for value in ({'turns':[{'dir':'left','atM':i/10} for i in range(1,6)]},
                      {'L':12,'d':3,'turns':[{'dir':'left','atM':4},{'dir':'right','atM':8}]}):
            rejected=self.client.post('/api/v1/deployments',headers=self.headers,json={**packet,**value})
            self.assertEqual(rejected.json()['error']['code'],'route_budget_exceeded')
        too_many=self.client.post('/api/v1/deployments',headers=self.headers,json={**packet,'slaves':packet['slaves']*2})
        self.assertEqual((too_many.status_code,too_many.json()['error']['code']),(409,'deployment_capacity_exceeded'))
        self.assertEqual(self.db.scalar(select(func.count(CooperationPlan.id)).where(CooperationPlan.user_id==self.user.id)),0)
        self.assertEqual(self.db.scalar(select(func.count(GatewayCommand.id)).where(GatewayCommand.device_id==self.device.id)),0)

    def test_sequential_multi_turn_delivery_preserves_child_route_and_verification(self):
        self.prepare_cooperation()
        packet={**self.deployment_payload(),'turns':[{'dir':'left','atM':.2},{'dir':'right','atM':.4}]}
        response=self.client.post('/api/v1/deployments',headers=self.headers,json=packet)
        self.assertEqual(response.status_code,201,response.text)
        identity=response.json()['deploymentId'];path='/api/v1/deployments/'+identity
        route=self.start_app_deployment(identity)
        self.assertEqual(len(route['steps']),5)
        self.coop_poll(route,status='accepted',armed=True,moving=True,deployment_state='deploying',
            deployment_id=route['command_id'],task_revision=route['task_revision'],deployment_step=4,step_progress_percent=50)
        current=self.client.get(path,headers=self.headers).json()
        self.assertEqual(current['devices'][0]['traveledM'],.4)
        self.assertEqual(current['devices'][0]['nextTurnIndex'],1)
        next_arm=self.coop_poll(route,armed=False,moving=False,deployment_state='deployed',deployment_step=5,step_progress_percent=100)['command']
        self.assertEqual((next_arm['action'],next_arm['target_device_code']),('arm',self.slave.device_code))
        self.coop_status['slaves'][0].update(armed=True)
        child=self.coop_poll(next_arm)['command']
        self.assertEqual(child['steps'],route['steps'][:3])
        self.coop_status['slaves'][0].update(task_id=child['command_id'],task_revision=child['task_revision'],task_state='deployed',
            armed=False,moving=False,step=3,step_progress_percent=100)
        self.coop_poll(child)
        final=self.client.get(path,headers=self.headers).json()
        self.assertEqual(final['state'],'pending_verify')
        self.assertEqual([m['nextTurnIndex'] for m in final['devices']],[2,1])
        self.assertTrue(all(m['arrived'] for m in final['devices']))

    def test_multi_turn_pose_becomes_unknown_during_manual_and_recovers_after_confirmed_receipt(self):
        path,parent=self.r8_paused(turns=[{'dir':'left','atM':.2},{'dir':'right','atM':.4}])
        before=self.client.get(path,headers=self.headers).json()
        self.assertEqual(before['devices'][0]['poseSource'],'route_progress_estimate')
        self.assertFalse(before['devices'][0]['poseMeasured'])
        self.assertEqual(before['devices'][0]['pos'],{'x':0,'y':0})
        moved=self.r8_manual(path,code=self.device.device_code)
        self.assertEqual(moved.status_code,202,moved.text)
        unknown=self.client.get(path,headers=self.headers).json()['devices'][0]
        self.assertFalse(unknown['poseAvailable']);self.assertNotIn('pos',unknown);self.assertNotIn('headingDeg',unknown)
        self.assertEqual(unknown['poseSource'],'unknown_after_manual_intervention')
        jog=self.coop_poll()['command']
        self.coop_status['distance_cooperation'].update(manual_active=True,manual_used=True)
        self.coop_poll(jog,status='accepted',moving=True)
        self.r8_manual(path,seq=2,code=self.device.device_code,action='stop')
        stop=self.coop_poll()['command']
        self.coop_status['distance_cooperation']['manual_active']=False
        self.coop_poll(stop,moving=False)
        resumed=self.client.post(path+'/resume',headers=self.headers,json={'commandId':'turn-resume','confirmed':True,'position_confirmed':True})
        self.assertEqual(resumed.status_code,202,resumed.text)
        self.assertNotIn('pos',resumed.json()['devices'][0])
        resume=self.coop_poll()['command']
        self.coop_status['distance_cooperation'].update(state='resuming',pause_ready=False)
        self.coop_poll(resume,status='accepted')
        self.assertNotIn('pos',self.client.get(path,headers=self.headers).json()['devices'][0])
        self.coop_status['distance_cooperation'].update(state='leader_running',manual_used=False)
        self.coop_poll(resume,moving=True,deployment_state='deploying',deployment_step=3,step_progress_percent=0)
        current=self.client.get(path,headers=self.headers).json()['devices'][0]
        self.assertTrue(current['poseAvailable']);self.assertFalse(current['poseMeasured'])
        self.assertEqual(current['pos'],{'x':0,'y':.2});self.assertEqual(current['headingDeg'],270)
        self.assertEqual(current['nextTurnIndex'],1)

    def test_r7_app_distance_trigger_tracks_both_routes_and_never_sends_slave_directly(self):
        self.prepare_distance_cooperation()
        identity=self.app_deployment()
        path=f'/api/v1/deployments/{identity}'
        before=self.client.get(path,headers=self.headers).json()
        self.assertEqual((before['executionMode'],before['chain']['mode']),('distance','leader_path_distance'))
        self.assertFalse(before['capabilities']['manual'])
        self.assertNotIn('pos',before['devices'][0])
        self.assertNotIn('headingDeg',before['devices'][0])
        self.assertFalse(before['devices'][0]['poseAvailable'])
        request={'commandId':'start-distance','confirmed':True,'precheck':{'startLineConfirmed':True,'orderConfirmed':True,'safetyConfirmed':True}}
        started=self.client.post(path+'/start',headers=self.headers,json=request)
        self.assertEqual(started.status_code,202,started.text)
        command=self.coop_poll()['command']
        self.assertEqual(command['action'],'distance_deploy')
        self.assertEqual((command['steps'],command['slave_steps'],command['launch_distance_cm']),
            ([{'action':'forward','value':60}],[{'action':'forward','value':40}],20))
        self.assertEqual(command['slave_boot_id'],'12345678')
        self.assertFalse(command['hold'])
        self.assertNotEqual(command['command_id'],command['slave_task_id'])
        legacy_status=self.client.get('/api/v1/device/status',params={'device_code':self.device.device_code},headers=self.headers)
        self.assertEqual(legacy_status.status_code,200,legacy_status.text)
        self.assertEqual(legacy_status.json()['task']['commandId'],command['command_id'])
        repeated=self.coop_poll()['command']
        self.assertEqual((repeated['command_id'],repeated['seq'],repeated['slave_task_id']),
            (command['command_id'],command['seq'],command['slave_task_id']))
        self.assertEqual(self.client.post(path+'/start',headers=self.headers,json=request).json()['commandId'],command['command_id'])
        group={'state':'preparing','command_id':command['command_id'],'slave_task_id':command['slave_task_id'],
            'launch_distance_cm':20,'leader_travelled_cm':0,'follower_triggered':False,'distance_source':'encoder_path_estimate','reason':''}
        self.coop_status['distance_cooperation']=group
        self.assertIsNone(self.coop_poll(command,status='accepted')['command'])
        self.coop_status['slaves'][0].update(armed=True)
        group['state']='leader_running'
        self.coop_poll(armed=True,moving=True,deployment_state='deploying',deployment_id=command['command_id'],task_revision=command['task_revision'])
        slave={**command,'command_id':command['slave_task_id'],'action':'deploy','target_device_code':self.slave.device_code,'task_revision':command['slave_task_revision']}
        group.update(state='both_running',leader_travelled_cm=22.5,follower_triggered=True)
        self.coop_status['slaves'][0].update(task_id=slave['command_id'],task_revision=slave['task_revision'],task_state='deploying',moving=True,step=1,total=1,step_progress_percent=10)
        self.assertIsNone(self.coop_poll(slave,status='accepted')['command'])
        actual=self.client.get(path,headers=self.headers).json()
        self.assertEqual(actual['devices'][0]['traveledM'],0.225)
        self.assertTrue(actual['devices'][1]['reachedInterval'])
        master={**command,'action':'deploy'}
        group['leader_travelled_cm']=60
        self.coop_poll(master,armed=False,moving=False,deployment_state='deployed')
        self.assertEqual(self.db.get(GatewayCommand,command['command_id']).status,'accepted')
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'running')
        group['state']='completed'
        self.coop_status['slaves'][0].update(task_state='deployed',moving=False,armed=False)
        self.coop_poll(slave)
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'running')
        done=self.coop_poll(command)
        self.assertIsNone(done['command'])
        final=self.client.get(path,headers=self.headers).json()
        self.assertEqual(final['state'],'pending_verify')
        self.assertTrue(all(n['arrived'] for n in final['devices']))
        self.assertEqual(done['event_ack'],self.event_seq)
        self.assertEqual(self.client.post(path+'/pause',headers=self.headers,json={'commandId':'late-pause'}).status_code,202)

    def test_r7_direct_command_is_idempotent_and_stop_cancels_entire_group(self):
        self.prepare_distance_cooperation()
        packet={'action':'distance_deploy','client_id':'b'*32,'request_seq':1,'steps':[{'action':'forward','value':50}],
            'slave_steps':[{'action':'forward','value':30}],'launch_distance_cm':20}
        response=self.web.post(f'/api/v1/gateway/devices/{self.device.device_code}/command',headers=self.web_headers,json=packet)
        self.assertEqual(response.status_code,202,response.text)
        repeated=self.web.post(f'/api/v1/gateway/devices/{self.device.device_code}/command',headers=self.web_headers,json=packet)
        self.assertEqual(repeated.json()['command_id'],response.json()['command_id'])
        command=self.coop_poll()['command']
        self.coop_status['distance_cooperation']={'state':'leader_running','command_id':command['command_id'],
            'slave_task_id':command['slave_task_id'],'leader_travelled_cm':10,'follower_triggered':False}
        self.coop_poll(command,status='accepted',armed=True,moving=True,deployment_state='deploying',deployment_id=command['command_id'],task_revision=command['task_revision'])
        path=f'/api/v1/gateway/devices/{self.device.device_code}/cooperation/control'
        paused=self.web.post(path,headers=self.web_headers,json={'action':'pause'})
        self.assertEqual((paused.status_code,paused.json()['error']['code']),(409,'distance_control_not_supported'))
        stopped=self.web.post(path,headers=self.web_headers,json={'action':'stop'})
        self.assertEqual(stopped.json()['state'],'aborted')
        stop=self.coop_poll()['command']
        self.assertEqual((stop['action'],stop['target_device_code']),('disarm',self.device.device_code))
        self.assertEqual(self.db.get(GatewayCommand,command['slave_task_id']).status,'cancelled')

    def test_r7_web_automatically_disarms_both_before_one_group_command(self):
        self.prepare_distance_cooperation()
        self.coop_status['slaves'][0]['armed']=True
        self.coop_poll(armed=True)
        response=self.web.post(f'/api/v1/gateway/devices/{self.device.device_code}/cooperation/start',headers=self.web_headers,json={
            'execution_mode':'distance','task_phase':'recovery','launch_distance_cm':10,'nodes':[
                {'target_device_code':self.device.device_code,'steps':[{'action':'forward','value':30}]},
                {'target_device_code':self.slave.device_code,'steps':[{'action':'backward','value':20}]}]})
        self.assertEqual(response.status_code,200,response.text)
        master_stop=self.coop_poll()['command']
        self.assertEqual(master_stop['action'],'disarm')
        slave_stop=self.coop_poll(master_stop,armed=False)['command']
        self.assertEqual((slave_stop['action'],slave_stop['target_device_code']),('disarm',self.slave.device_code))
        self.coop_status['slaves'][0]['armed']=False
        group=self.coop_poll(slave_stop)['command']
        self.assertEqual((group['action'],group['task_phase']),('distance_deploy','recovery'))
        self.assertEqual(group['slave_steps'],[{'action':'backward','value':20}])
        self.assertFalse(any(r.action=='arm' for r in self.db.scalars(select(GatewayCommand).where(GatewayCommand.device_id==self.device.id))))
        self.coop_status['slaves'][0]['boot_id']='87654321'
        stopped=self.coop_poll()['command']
        self.assertEqual((stopped['action'],stopped['target_device_code']),('disarm',self.device.device_code))
        current=self.web.get(f'/api/v1/gateway/devices/{self.device.device_code}',headers=self.web_headers).json()['cooperation']
        self.assertEqual((current['state'],current['reason']),('aborted','target_restarted'))

    def test_r7_invalid_routes_and_missing_capability_do_not_queue_motion(self):
        self.prepare_cooperation()
        packet={'action':'distance_deploy','client_id':'b'*32,'request_seq':1,'steps':[{'action':'forward','value':50}],
            'slave_steps':[{'action':'forward','value':30}],'launch_distance_cm':20}
        endpoint=f'/api/v1/gateway/devices/{self.device.device_code}/command'
        before=self.db.scalar(select(func.count()).select_from(GatewayCommand))
        missing=self.web.post(endpoint,headers=self.web_headers,json=packet)
        self.assertEqual((missing.status_code,missing.json()['error']['code']),(409,'distance_cooperation_not_supported'))
        self.coop_poll(distance_cooperation_capable=True)
        for bad in ({'launch_distance_cm':51},{'launch_distance_cm':0},{'launch_distance_cm':True},
            {'slave_steps':[{'action':'forward','value':501}]},{'slave_steps':[{'action':'forward','value':500}]*3}):
            response=self.web.post(endpoint,headers=self.web_headers,json={**packet,**bad})
            self.assertEqual(response.status_code,422,response.text)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand)),before)

    def test_app_pause_during_start_preserves_state_and_requires_explicit_resume(self):
        self.prepare_cooperation()
        identity=self.app_deployment();path=f'/api/v1/deployments/{identity}'
        request={'commandId':'start-suspend','confirmed':True,'precheck':{'startLineConfirmed':True,'orderConfirmed':True,'safetyConfirmed':True}}
        self.assertEqual(self.client.post(path+'/start',headers=self.headers,json=request).status_code,202)
        arm=self.coop_poll()['command']
        paused=self.client.post(path+'/pause',headers=self.headers,json={'commandId':'pause-starting'})
        self.assertEqual((paused.status_code,paused.json()['state']),(202,'starting'))
        stop=self.coop_poll()['command']
        self.assertEqual(stop['action'],'disarm')
        self.assertIsNone(self.coop_poll(stop,armed=False)['command'])
        self.assertIsNone(self.coop_poll(arm,armed=True)['command'])
        self.coop_poll(armed=False)
        resumed=self.client.post(path+'/resume',headers=self.headers,json={'commandId':'resume-starting','confirmed':True})
        self.assertEqual(resumed.status_code,202,resumed.text)
        new_arm=self.coop_poll()['command']
        self.assertNotEqual(new_arm['command_id'],arm['command_id'])
        self.assertEqual(self.coop_poll(new_arm,armed=True)['command']['action'],'deploy')

    def test_manual_contract_reports_firmware_gap_and_legacy_commands_cannot_bypass_plan(self):
        self.prepare_cooperation()
        identity=self.app_deployment();route=self.start_app_deployment(identity)
        path=f'/api/v1/deployments/{identity}'
        value={'commandId':'manual-1','sessionId':'hold-1','seq':1,'device_code':self.device.device_code,'device_type':'master_cone','dir':'fwd'}
        self.assertEqual(self.client.post(path+'/manual/move',headers=self.headers,json=value).json()['error']['code'],'deployment_not_paused')
        self.coop_poll(route,status='accepted',armed=True,moving=True,deployment_id=route['command_id'],deployment_state='deploying',task_revision=route['task_revision'])
        self.assertEqual(self.client.post(path+'/pause',headers=self.headers,json={'commandId':'pause-manual'}).status_code,202)
        pause=self.coop_poll()['command']
        self.coop_poll(pause,armed=True,moving=False,deployment_state='paused')
        before=self.db.scalar(select(func.count()).select_from(GatewayCommand))
        rejected=self.client.post(path+'/manual/move',headers=self.headers,json=value)
        self.assertEqual((rejected.status_code,rejected.json()['error']['code']),(409,'manual_control_not_supported'))
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand)),before)
        for code in (self.device.device_code,self.slave.device_code):
            response=self.client.post('/api/v1/device/command',headers=self.headers,json={'device_code':code,'type':'manual_stop'})
            self.assertEqual((response.status_code,response.json()['accepted'],response.json()['reason']),(200,False,'deployment_managed'))
        value.pop('dir')
        self.assertTrue(self.client.post(path+'/manual/stop',headers=self.headers,json=value).json()['ignored'])
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand)),before)
        self.assertEqual(self.client.post(path+'/pause',headers=self.headers,json={'reason':'manual_intervention'}).status_code,202)

    def coop_poll(self, command=None, status='completed', reason='', **updates):
        self.coop_status.update(updates)
        events = []
        if command:
            self.event_seq += 1
            events = [dict(event_seq=self.event_seq, command_id=command['command_id'],
                target_device_code=command['target_device_code'], task_revision=command['task_revision'],
                action=command['action'], status=status, reason=reason)]
        return self.exchange(self.coop_status, events=events, event_base=self.event_seq-len(events))

    def app_deployment(self, **values):
        response = self.client.post('/api/v1/deployments', headers=self.headers, json={
            'clientRequestId':secrets.token_hex(16), 'name':'回滚布设', 'lane':1,
            'master':{'device_code':self.device.device_code,'device_type':'master_cone','binding_code':'123456'}, 'slaves':[{'device_code':self.slave.device_code,'device_type':'slave_cone','binding_code':'654321','order':1}],
            'L':0.6,'d':0.2,'note':'',**values})
        self.assertEqual(response.status_code,201,response.text)
        return response.json()['deploymentId']

    def start_app_deployment(self, identity):
        response = self.client.post(f'/api/v1/deployments/{identity}/start',headers=self.headers,json={
            'commandId':'start-request','confirmed':True,
            'precheck':{'startLineConfirmed':True,'orderConfirmed':True,'safetyConfirmed':True}})
        self.assertEqual(response.status_code,202,response.text)
        arm = self.coop_poll()['command']
        self.assertEqual(arm['action'],'arm')
        route = self.coop_poll(arm, armed=True)['command']
        self.assertEqual(route['action'],'deploy')
        return route

    def test_replay_ack_contiguous_duplicate_gap_restart_and_untrusted_cloud_fields(self):
        self.prepare_cooperation(slave_online=False)
        events = [dict(event_seq=i,command_id=str(i)*32,task_revision=0,
            target_device_code=self.device.device_code,action='arm',status='completed',reason='old') for i in (1,2)]
        first = self.exchange(self.coop_status,events=events,event_base=0)
        self.assertEqual(first['event_ack'],2)
        self.assertEqual(self.exchange(self.coop_status,events=events,event_base=0)['event_ack'],2)
        gap={**events[0],'event_seq':4}
        self.assertEqual(self.exchange(self.coop_status,events=[gap],event_base=99)['event_ack'],2)
        self.assertEqual(self.exchange(self.coop_status,events=[{**gap,'event_seq':3},gap],event_base=2)['event_ack'],4)
        self.assertEqual(self.exchange({**self.coop_status,'_cloud_events':{'boot':self.boot,'ack':999}},events=[],event_base=4)['event_ack'],4)
        self.boot='8'*16
        self.assertEqual(self.exchange(self.coop_status,events=[events[0]],event_base=0)['event_ack'],1)

    def test_slave_target_commands_bind_current_boot_and_offline_does_not_block_master(self):
        self.prepare_cooperation(slave_online=False)
        rejected=self.command('arm',target_device_code=self.slave.device_code)
        self.assertEqual(rejected.status_code,409,rejected.text)
        self.assertEqual(self.command('arm').status_code,202)
        actual=self.coop_poll()['command']
        self.assertEqual(actual['target_device_code'],self.device.device_code)
        self.coop_poll(actual,armed=True)
        self.coop_status['slaves'][0].update(online=True,boot_id='12345678',task_state='idle')
        self.coop_poll()
        queued=self.command('arm',target_device_code=self.slave.device_code)
        self.assertEqual(queued.status_code,202,queued.text)
        forwarded=self.coop_poll()['command']
        self.assertEqual((forwarded['target_device_code'],forwarded['target_boot_id'],forwarded['boot_id']),
            (self.slave.device_code,'12345678',self.boot))
        trace=self.web.get('/api/v1/port-debug/messages?source=business&limit=500',headers=self.web_headers)
        self.assertEqual(trace.status_code,200)
        self.assertTrue(any(row.get('target_device_code') == self.slave.device_code for row in trace.json()['messages']))
        self.assertEqual(self.command('forward',target_device_code=self.slave.device_code).status_code,409)
        self.assertEqual(self.client.post('/command',json={'action':'arm','client_id':'b'*32,'request_seq':99}).status_code,401)

    def test_app_sequential_deployment_pause_resume_and_verification_entire_chain(self):
        self.prepare_cooperation()
        ledger=self.client.get('/api/v1/devices?role=slave',headers=self.headers).json()['devices']
        self.assertEqual([r['device_code'] for r in ledger],[self.slave.device_code])
        self.assertEqual(ledger[0]['deviceType'],'cone')
        self.assertEqual(self.client.get('/api/v1/device-sets',params={'master_code':self.device.device_code},headers=self.other_headers).status_code,403)
        identity=self.app_deployment()
        self.assertEqual(self.client.get(f'/api/v1/deployments/{identity}',headers=self.other_headers).status_code,404)
        route=self.start_app_deployment(identity)
        self.assertEqual(self.coop_poll(route,armed=True,moving=True,deployment_state='deployed',deployment_id=route['command_id'],task_revision=route['task_revision'])['command'],None)
        # Completion alone cannot start another device until actual parked/disarmed.
        arm=self.coop_poll(armed=False,moving=False)['command']
        self.assertEqual((arm['action'],arm['target_device_code']),('arm',self.slave.device_code))
        self.coop_status['slaves'][0].update(armed=True)
        slave_route=self.coop_poll(arm)['command']
        self.assertEqual(slave_route['action'],'deploy')
        self.coop_status['slaves'][0].update(task_id=slave_route['command_id'],task_revision=slave_route['task_revision'],task_state='deploying',moving=True)
        self.coop_poll(slave_route,status='accepted')
        response=self.client.post(f'/api/v1/deployments/{identity}/pause',headers=self.headers,json={'commandId':'pause-1','reason':'人员穿越'})
        self.assertEqual(response.status_code,202,response.text)
        pause=self.coop_poll()['command']; self.assertEqual(pause['task_id'],slave_route['command_id'])
        self.coop_status['slaves'][0].update(task_state='paused',moving=False)
        self.coop_poll(pause)
        current=self.client.get(f'/api/v1/deployments/{identity}',headers=self.headers).json()
        self.assertEqual(current['state'],'paused')
        response=self.client.post(f'/api/v1/deployments/{identity}/resume',headers=self.headers,json={'commandId':'resume-1','confirmed':True})
        self.assertEqual(response.status_code,202,response.text)
        resume=self.coop_poll()['command']
        self.coop_status['slaves'][0].update(task_state='deploying',moving=True)
        self.coop_poll(resume)
        self.coop_status['slaves'][0].update(task_state='deployed',moving=False,armed=False)
        self.coop_poll(slave_route)
        path=f'/api/v1/deployments/{identity}'
        current=self.client.get(path,headers=self.headers).json()
        self.assertEqual(current['state'],'pending_verify')
        self.assertTrue(all(d['arrived'] for d in current['devices']))
        self.assertEqual(self.client.post(path+'/complete',headers=self.headers,json={'commandId':'too-early'}).status_code,409)
        for code in (self.device.device_code,self.slave.device_code):
            current=self.client.get(path,headers=self.headers).json()
            verified=self.client.post(path+'/verify',headers=self.headers,json={'device_code':code,'device_type':'master_cone' if code==self.device.device_code else 'slave_cone','result':'pass','revision':current['revision'],'note':'现场核验'})
            self.assertEqual(verified.status_code,200,verified.text)
        complete=self.client.post(path+'/complete',headers=self.headers,json={'commandId':'complete-1'})
        self.assertEqual((complete.status_code,complete.json()['result']),(200,'completed'))
        self.assertEqual(self.client.post(path+'/complete',headers=self.headers,json={'commandId':'complete-1'}).json()['result'],'completed')
        console=self.web.get(f'/api/v1/gateway/devices/{self.device.device_code}',headers=self.web_headers).json()
        self.assertEqual(console['cooperation']['state'],'deployment_verified')
        self.assertGreater(console['event_ack'],0)

    def test_long_routes_triangle_category_and_unregistered_slave_are_explicitly_rejected(self):
        self.prepare_cooperation()
        request={'clientRequestId':'long','name':'超限','lane':1,'master':{'device_code':self.device.device_code,'device_type':'master_cone','binding_code':'123456'},
            'slaves':[{'device_code':self.slave.device_code,'device_type':'slave_cone','binding_code':'654321','order':1}],'L':60,'d':10}
        response=self.client.post('/api/v1/deployments',headers=self.headers,json=request)
        self.assertEqual((response.status_code,response.json()['error']['code']),(400,'route_budget_exceeded'))
        self.assertEqual(self.command('arm',target_device_code='UNKNOWN-SLAVE').status_code,403)
        self.device.device_type='triangle';self.db.commit()
        response=self.web.post(f'/api/v1/gateway/devices/{self.device.device_code}/cooperation/start',headers=self.web_headers,
            json={'nodes':[{'target_device_code':self.device.device_code,'steps':[{'action':'forward','value':20}]}]})
        self.assertEqual(response.status_code,409,response.text)

    def test_console_stop_cancels_offline_distance_task_without_faking_parking(self):
        from app.models import CooperationPlan
        from app.services import cooperation
        path, parent = self.r8_running()
        plan = cooperation.active(self.db, self.device.id)
        state = self.db.get(GatewayDevice, self.device.id)
        state.last_seen_at = gateway.utc() - timedelta(seconds=30)
        raw_status = dict(state.status)
        before = self.db.scalar(select(func.count()).select_from(GatewayCommand))
        self.db.commit()
        response = self.command('stop', target_device_code=self.slave.device_code)
        self.assertEqual(response.status_code, 202, response.text)
        result = response.json()
        self.assertTrue(result['task_cancelled'])
        self.assertEqual((result['status'], result['command_id']), ('cancelled', None))
        self.assertEqual(result['cooperation']['state'], 'aborted')
        self.assertEqual(result['stop_request']['status'], 'unavailable')
        self.assertIsNone(cooperation.active(self.db, self.device.id))
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand)), before)
        self.assertEqual(self.db.get(GatewayDevice, self.device.id).status, raw_status)
        for identity in (parent['command_id'], parent['slave_task_id']):
            self.assertEqual(self.db.get(GatewayCommand, identity).status, 'cancelled')
        self.assertEqual(self.client.get(path, headers=self.headers).json()['state'], 'aborted')
        # Late route completion cannot restore the reservation or dispatch motion.
        self.assertIsNone(self.coop_poll(parent, moving=False, armed=False, deployment_state='deployed')['command'])
        self.assertEqual(self.db.get(CooperationPlan, plan.id).state, 'aborted')
        audit = self.db.scalar(select(OperationLog).where(OperationLog.resource_id == self.device.id,
            OperationLog.action == 'cooperation_cancelled'))
        self.assertEqual(audit.details['stop_request']['status'], 'unavailable')

    def test_console_stop_releases_unreachable_slave_and_requests_gateway_disarm(self):
        from app.services import cooperation
        self.prepare_cooperation()
        identity = self.app_deployment()
        parent = self.start_app_deployment(identity)
        arm = self.coop_poll(parent, armed=False, moving=False, deployment_state='deployed',
            deployment_id=parent['command_id'], task_revision=parent['task_revision'])['command']
        self.coop_status['slaves'][0].update(armed=True)
        route = self.coop_poll(arm)['command']
        self.coop_status['slaves'][0].update(task_id=route['command_id'], task_revision=route['task_revision'],
            task_state='deploying', moving=True)
        self.coop_poll(route, status='accepted')
        state = self.db.get(GatewayDevice, self.device.id)
        state.status = {**state.status, 'slaves': [{**state.status['slaves'][0], 'online': False}]}
        self.db.commit()
        response = self.command('stop')
        self.assertEqual(response.status_code, 202, response.text)
        result = response.json()
        self.assertEqual(result['stop_request']['status'], 'partial')
        self.assertEqual(result['stop_request']['unavailable_targets'],
            [{'device_code': self.slave.device_code, 'reason': 'slave_offline'}])
        self.assertIsNone(cooperation.active(self.db, self.device.id))
        self.assertEqual(self.db.get(GatewayCommand, route['command_id']).status, 'cancelled')
        stop = self.coop_poll()['command']
        self.assertEqual((stop['action'], stop['target_device_code']), ('disarm', self.device.device_code))

    def test_cooperation_stop_cancels_offline_ready_blocked_and_unverified_tasks(self):
        from app.models import CooperationPlan
        from copy import deepcopy
        self.prepare_cooperation()
        identity = self.app_deployment()
        plan = self.db.get(CooperationPlan, identity)
        state = self.db.get(GatewayDevice, self.device.id)
        endpoint = f'/api/v1/gateway/devices/{self.device.device_code}/cooperation/control'
        for phase in ('ready', 'blocked', 'pending_verify', 'paused'):
            with self.subTest(phase=phase):
                plan.state = phase
                data = deepcopy(plan.data)
                data['_manual'] = {'active': True}
                data['_manual_sessions'] = {'old-session': {'closed': False}}
                plan.data = data
                state.last_seen_at = gateway.utc() - timedelta(seconds=30)
                self.db.commit()
                response = self.web.post(endpoint, headers=self.web_headers, json={'action': 'stop'})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['state'], 'aborted')
                self.assertEqual(response.json()['stop_request']['status'], 'unavailable')
                self.assertFalse(plan.data['_manual']['active'])
                self.assertTrue(plan.data['_manual_sessions']['old-session']['closed'])

    def test_console_cancel_checks_permissions_sequences_and_rolls_back_commit_failure(self):
        from app.services import cooperation
        self.prepare_cooperation()
        self.app_deployment()
        plan = cooperation.active(self.db, self.device.id)
        state = self.db.get(GatewayDevice, self.device.id)
        state.control_clients = {'b' * 32: {'seq': 10, 'user_id': self.admin.id}}
        self.db.commit()
        endpoint = f'/api/v1/gateway/devices/{self.device.device_code}/command'
        packet = {'action': 'stop', 'client_id': 'b' * 32, 'request_seq': 10}
        self.assertEqual(self.web.post(endpoint, json=packet).status_code, 401)
        self.assertEqual(self.web.post(endpoint, headers=self.other_headers, json=packet).status_code, 403)
        stale = self.web.post(endpoint, headers=self.web_headers, json=packet)
        self.assertEqual(stale.json()['error']['code'], 'stale_operator_request')
        self.assertEqual(plan.state, 'ready')
        before = self.db.scalar(select(func.count()).select_from(GatewayCommand))
        with patch.object(self.db, 'commit', side_effect=RuntimeError('fixture commit failed')), patch.object(gateway.hub, 'publish') as publish:
            response = self.web.post(endpoint, headers=self.web_headers, json={**packet, 'request_seq': 11})
        self.assertEqual(response.status_code, 500)
        publish.assert_not_called()
        self.assertEqual(cooperation.active(self.db, self.device.id).state, 'ready')
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand)), before)

    def test_console_stop_cancels_online_distance_group_and_future_app_segments(self):
        path, parent = self.r8_running()
        row = self.db.get(GatewayCommand, parent['command_id'])
        row.payload = {**row.payload, '_app': {'next_steps': [{'action': 'forward', 'value': 20}]}}
        self.db.commit()
        response = self.command('stop')
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()['stop_request']['status'], 'queued')
        self.assertTrue(self.db.get(GatewayCommand, parent['command_id']).payload['_app']['cancelled'])
        self.assertEqual(self.client.get(path, headers=self.headers).json()['state'], 'aborted')
        stop = self.coop_poll()['command']
        self.assertEqual((stop['action'], stop['target_device_code']), ('disarm', self.device.device_code))
        self.assertEqual(self.db.get(GatewayCommand, parent['slave_task_id']).status, 'cancelled')
        self.assertIsNone(self.coop_poll(stop, armed=False, moving=False)['command'])

    def test_web_custom_relay_prepares_enabled_targets_and_delivers_all_steps_in_order(self):
        self.prepare_cooperation()
        self.coop_status['slaves'][0]['armed'] = True
        self.coop_poll(armed=True)
        steps = [{'action':'forward','value':30}, {'action':'right','value':45}, {'action':'wait','value':500}]
        path=f'/api/v1/gateway/devices/{self.device.device_code}/cooperation'
        response=self.web.post(path+'/start',headers=self.web_headers,json={
            'task_phase':'recovery','nodes':[{'target_device_code':code,'pwm':80,'steps':steps}
                for code in (self.device.device_code,self.slave.device_code)]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['state'],'preparing')
        from app.api.deployments import app_snapshot
        from app.models import CooperationPlan
        current_app=app_snapshot(self.db,self.db.get(CooperationPlan,response.json()['deploymentId']))
        self.assertEqual(current_app['state'],'starting')
        self.assertEqual(current_app['devices'][0]['startCommand']['state'],'queued')
        prepare=self.coop_poll()['command']
        self.assertEqual((prepare['action'],prepare['target_device_code']),('disarm',self.device.device_code))
        # Parked status alone cannot replace the preparation receipt.
        self.assertEqual(self.coop_poll(armed=False)['command']['command_id'],prepare['command_id'])
        arm=self.coop_poll(prepare)['command']
        self.assertEqual(arm['action'],'arm')
        master=self.coop_poll(arm,armed=True)['command']
        self.assertEqual((master['action'],master['steps'],master['pwm'],master['task_phase']),('deploy',steps,80,'recovery'))
        # No slave command while the current target still reports motion.
        self.assertIsNone(self.coop_poll(master,armed=True,moving=True,deployment_state='deployed',
            deployment_id=master['command_id'],task_revision=master['task_revision'])['command'])
        prepare_slave=self.coop_poll(armed=False,moving=False)['command']
        self.assertEqual((prepare_slave['action'],prepare_slave['target_device_code'],prepare_slave['target_boot_id']),
            ('disarm',self.slave.device_code,'12345678'))
        self.coop_status['slaves'][0]['armed']=False
        slave_arm=self.coop_poll(prepare_slave)['command']
        self.assertEqual((slave_arm['action'],slave_arm['target_device_code']),('arm',self.slave.device_code))
        self.coop_status['slaves'][0]['armed']=True
        slave=self.coop_poll(slave_arm)['command']
        self.assertEqual((slave['action'],slave['steps'],slave['pwm'],slave['task_phase'],slave['target_boot_id']),
            ('deploy',steps,80,'recovery','12345678'))
        self.coop_status['slaves'][0].update(task_id=slave['command_id'],task_revision=slave['task_revision'],
            task_state='deployed',armed=False,moving=False)
        done=self.coop_poll(slave)
        self.assertIsNone(done['command'])
        self.assertEqual(done['event_ack'],self.event_seq)
        current=self.web.get(f'/api/v1/gateway/devices/{self.device.device_code}',headers=self.web_headers).json()['cooperation']
        self.assertEqual(current['state'],'awaiting_recovery_verification')
        self.assertEqual([node['result'] for node in current['nodes']],['arrived','arrived'])
        verified=self.web.post(path+'/control',headers=self.web_headers,json={'action':'verify','confirmed':True})
        self.assertEqual(verified.json()['state'],'recovery_verified')

    def test_web_relay_does_not_skip_offline_moving_or_failed_targets(self):
        self.prepare_cooperation(slave_online=False)
        path=f'/api/v1/gateway/devices/{self.device.device_code}/cooperation'
        value={'nodes':[{'target_device_code':code,'steps':[{'action':'forward','value':30}]}
            for code in (self.device.device_code,self.slave.device_code)]}
        before=self.db.scalar(select(func.count()).select_from(GatewayCommand))
        rejected=self.web.post(path+'/start',headers=self.web_headers,json=value)
        self.assertEqual(rejected.status_code,409,rejected.text)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand)),before)
        self.coop_status['slaves'][0].update(online=True,boot_id='12345678',task_state='idle')
        self.coop_poll(moving=True,armed=True)
        rejected=self.web.post(path+'/start',headers=self.web_headers,json=value)
        self.assertEqual(rejected.status_code,409,rejected.text)
        self.coop_poll(moving=False,armed=False)
        self.assertEqual(self.web.post(path+'/start',headers=self.web_headers,json=value).status_code,200)
        arm=self.coop_poll()['command']
        master=self.coop_poll(arm,armed=True)['command']
        self.assertIsNone(self.coop_poll(master,status='rejected',reason='encoder_stall',armed=False,moving=False,
            deployment_id=master['command_id'],deployment_state='failed',task_revision=master['task_revision'])['command'])
        current=self.web.get(f'/api/v1/gateway/devices/{self.device.device_code}',headers=self.web_headers).json()['cooperation']
        self.assertEqual((current['state'],current['reason']),('blocked','encoder_stall'))
        self.assertFalse(any(row.payload.get('target_device_code')==self.slave.device_code
            for row in self.db.scalars(select(GatewayCommand).where(GatewayCommand.device_id==self.device.id))))
        stopped=self.web.post(path+'/control',headers=self.web_headers,json={'action':'stop'})
        self.assertEqual(stopped.json()['state'],'aborted')
        self.assertEqual(self.coop_poll()['command']['action'],'disarm')

    def test_web_relay_preparation_cannot_clear_an_emergency_stop_lock(self):
        self.prepare_cooperation()
        state=self.db.get(GatewayDevice,self.device.id)
        state.status={**state.status,'_cloud_app_estop_locked':True}
        self.db.commit()
        before=self.db.scalar(select(func.count()).select_from(GatewayCommand))
        response=self.web.post(f'/api/v1/gateway/devices/{self.device.device_code}/cooperation/start',headers=self.web_headers,
            json={'nodes':[{'target_device_code':code,'steps':[{'action':'forward','value':30}]}
                for code in (self.device.device_code,self.slave.device_code)]})
        self.assertEqual((response.status_code,response.json()['error']['code']),(409,'estop_locked'))
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand)),before)
        self.assertTrue(self.db.get(GatewayDevice,self.device.id).status['_cloud_app_estop_locked'])

    def test_retried_slave_uses_new_revision_and_old_completion_cannot_advance(self):
        self.prepare_cooperation()
        identity=self.app_deployment(); master=self.start_app_deployment(identity)
        slave_arm=self.coop_poll(master,armed=False,moving=False,deployment_state='deployed',deployment_id=master['command_id'],task_revision=master['task_revision'])['command']
        self.coop_status['slaves'][0].update(armed=True)
        route=self.coop_poll(slave_arm)['command']
        self.coop_status['slaves'][0].update(task_id=route['command_id'],task_revision=route['task_revision'],task_state='failed',armed=False,moving=False)
        self.coop_poll(route,status='rejected',reason='encoder_stall')
        path=f'/api/v1/deployments/{identity}'
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'blocked')
        response=self.client.post(path+'/retry',headers=self.headers,json={'requestId':'retry-once','type':'start_command','device_code':self.slave.device_code,'device_type':'slave_cone','stepSeq':2,'originalCommandId':route['command_id']})
        self.assertEqual(response.status_code,202,response.text)
        retry=self.coop_poll()['command']
        self.assertNotEqual(retry['command_id'],route['command_id'])
        self.assertGreater(retry['task_revision'],route['task_revision'])
        self.coop_status['slaves'][0].update(task_revision=retry['task_revision'],task_state='deploying',armed=True,moving=True)
        self.coop_poll(retry)
        # A late completion of the old version cannot finish the retried route.
        self.coop_status['slaves'][0].update(task_state='deployed',armed=False,moving=False)
        self.coop_poll(route)
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'running')
        current={**route,'task_revision':retry['task_revision']}
        self.coop_poll(current)
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'pending_verify')

    def test_skip_requires_device_quarantine_and_reboot_aborts_persistent_plan(self):
        self.prepare_cooperation()
        identity=self.app_deployment(); master=self.start_app_deployment(identity)
        arm=self.coop_poll(master,armed=False,moving=False,deployment_state='deployed',deployment_id=master['command_id'],task_revision=master['task_revision'])['command']
        self.coop_status['slaves'][0].update(armed=True)
        route=self.coop_poll(arm)['command']
        self.coop_status['slaves'][0].update(task_id=route['command_id'],task_revision=route['task_revision'],task_state='failed',armed=False,moving=False)
        self.coop_poll(route,status='rejected',reason='encoder_stall')
        path=f'/api/v1/deployments/{identity}'
        packet={'skipRequestId':'skip-1','device_code':self.slave.device_code,'device_type':'slave_cone','reason':'已移出路线','disposition':'removed_from_route',
            'confirmations':{'deviceStoppedOrRemoved':True,'nextPathSafe':True,'understandException':True}}
        response=self.client.post(path+'/skip',headers=self.headers,json=packet)
        self.assertEqual(response.status_code,202,response.text)
        skip=self.coop_poll()['command']
        self.coop_poll(skip)
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'skip_pending')
        self.coop_status['slaves'][0].update(task_state='skipped',quarantined=True,task_revision=skip['task_revision'])
        self.coop_poll()
        current=self.client.get(path,headers=self.headers).json()
        self.assertEqual(current['state'],'pending_verify')
        self.assertEqual((current['devices'][1]['phase'],current['devices'][1]['arrived']),('skipped_manual',False))
        self.boot='7'*16
        self.coop_poll()
        self.assertEqual(self.client.get(path,headers=self.headers).json()['state'],'aborted')

    def test_unchanged_heartbeats_do_not_invalidate_verification_revision(self):
        self.prepare_cooperation()
        identity=self.app_deployment()
        path=f'/api/v1/deployments/{identity}'
        before=self.client.get(path,headers=self.headers).json()['revision']
        self.coop_poll();self.coop_poll()
        self.assertEqual(self.client.get(path,headers=self.headers).json()['revision'],before)
        malformed=self.client.post(path+'/start',headers=self.headers,json={'commandId':'bad','confirmed':True,'precheck':None})
        self.assertEqual(malformed.status_code,400,malformed.text)
        unbind=self.client.delete(f'/api/v1/devices/{self.device.device_code}',headers=self.headers)
        self.assertEqual(unbind.status_code,409)

    def deployment_payload(self, request_id=None):
        return {'clientRequestId':request_id or secrets.token_hex(16),'name':'新版字段布设','lane':1,
            'master':{'device_code':self.device.device_code,'device_type':'master_cone','binding_code':'123456'},
            'slaves':[{'device_code':self.slave.device_code,'device_type':'slave_cone','binding_code':'654321','order':1}],
            'L':0.6,'d':0.2,'note':''}

    def test_new_app_device_type_filter_set_fields_and_authorized_code_round_trip(self):
        self.prepare_cooperation()
        for category,code in [('master_cone',self.device.device_code),('slave_cone',self.slave.device_code)]:
            response=self.client.get('/api/v1/devices',params={'device_type':category},headers=self.headers)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers.get('cache-control'),'no-store')
            records=response.json()['devices']
            self.assertEqual([r['device_code'] for r in records],[code])
            self.assertEqual(records[0]['device_type'],category)
            self.assertIsInstance(records[0]['binding_code'],str)
            self.assertIn('set_id',records[0]);self.assertIn('master_code',records[0])
        detail=self.client.get('/api/v1/devices/'+self.slave.device_code,headers=self.headers)
        self.assertEqual(detail.status_code,200)
        self.assertEqual(detail.json()['binding_code'],'654321')
        self.assertEqual(detail.json()['master_code'],self.device.device_code)
        sets=self.client.get('/api/v1/device-sets',params={'master_code':self.device.device_code},headers=self.headers).json()
        self.assertEqual(sets['master']['binding_code'],'123456')
        self.assertEqual(sets['slaves'][0]['binding_code'],'654321')
        self.assertEqual(sets['slaves'][0]['order'],1)
        self.assertEqual(self.client.get('/api/v1/devices',headers=self.other_headers).json()['devices'],[])
        public=self.web.get('/api/v1/devices',headers=self.web_headers).json()
        self.assertTrue(all(not any('binding_code' in key for key in row) for row in public))
        response=self.client.post('/api/v1/devices/bind',headers=self.headers,json={
            'device_code':self.slave.device_code,'device_type':'slave_cone','binding_code':'654321'})
        self.assertEqual((response.status_code,response.json()['error']['code']),(409,'slave_managed_by_master'))

    def test_new_app_master_object_checks_all_codes_and_never_persists_plaintext(self):
        from copy import deepcopy
        from app.models import CooperationPlan
        self.prepare_cooperation()
        original=self.deployment_payload('credential-check')
        before=self.db.scalar(select(func.count()).select_from(GatewayCommand))
        for side,field,value,code in [('master','binding_code','wrong','invalid_binding_code'),
            ('slave','binding_code','wrong','invalid_binding_code'),('master','device_type','triangle','invalid_device_type'),
            ('slave','device_type','triangle','invalid_device_type')]:
            packet=deepcopy(original);target=packet['master'] if side=='master' else packet['slaves'][0];target[field]=value
            response=self.client.post('/api/v1/deployments',headers=self.headers,json=packet)
            self.assertEqual((response.status_code,response.json()['error']['code']),(400,code),response.text)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand)),before)
        response=self.client.post('/api/v1/deployments',headers=self.headers,json=original)
        self.assertEqual(response.status_code,201,response.text)
        identity=response.json()['deploymentId']
        self.assertEqual([r['binding_code'] for r in response.json()['devices']],['123456','654321'])
        repeated=self.client.post('/api/v1/deployments',headers=self.headers,json=original)
        self.assertEqual(repeated.json()['deploymentId'],identity)
        plan=self.db.get(CooperationPlan,identity)
        def assert_no_code(value):
            if isinstance(value,dict):
                self.assertNotIn('binding_code',value)
                for item in value.values():assert_no_code(item)
            elif isinstance(value,list):
                for item in value:assert_no_code(item)
        assert_no_code(plan.data)
        self.assertNotEqual(self.device.binding_code_ciphertext,'123456')
        self.assertNotEqual(self.slave.binding_code_ciphertext,'654321')
        self.start_app_deployment(identity)
        assert_no_code(self.db.get(CooperationPlan,identity).data)
        current=self.client.get('/api/v1/deployments/'+identity,headers=self.headers).json()
        self.assertTrue(current['chain']['nextExpected']['device_code'])
        wrong=self.client.post(f'/api/v1/deployments/{identity}/retry',headers=self.headers,json={
            'requestId':'wrong-type','device_code':self.slave.device_code,'device_type':'triangle','type':'report','reportId':'old'})
        self.assertEqual((wrong.status_code,wrong.json()['error']['code']),(400,'invalid_device_type'))
        occupied=self.client.post('/api/v1/deployments',headers=self.headers,json={**original,'clientRequestId':'other'})
        self.assertEqual(occupied.status_code,409)
        self.assertEqual(occupied.json()['error']['detail']['deploymentId'],identity)

    def test_new_app_history_hides_live_codes_and_state_after_ownership_changes(self):
        self.prepare_cooperation()
        identity=self.app_deployment()
        self.assertEqual(self.client.delete('/api/v1/deployments/'+identity,headers=self.headers).status_code,204)
        self.assertEqual(self.client.delete('/api/v1/devices/'+self.device.device_code,headers=self.headers).status_code,204)
        response=self.client.post('/api/v1/devices/bind',headers=self.other_headers,json={
            'device_code':self.device.device_code,'device_type':'master_cone','binding_code':'123456'})
        self.assertEqual(response.status_code,201,response.text)
        history=self.client.get('/api/v1/deployments',headers=self.headers).json()['items']
        self.assertEqual(history[0]['deploymentId'],identity)
        self.assertTrue(all(m['binding_code'] is None and not m['online'] for m in history[0]['devices']))
        self.assertEqual(self.client.get('/api/v1/devices',headers=self.headers).json()['devices'],[])
        self.assertEqual(self.client.get('/api/v1/deployments/'+identity,headers=self.headers).status_code,403)

    def test_new_app_slave_codes_require_admin_configuration_and_unsupported_filter_is_not_ignored(self):
        self.prepare_cooperation()
        self.slave.binding_code_hash=None;self.slave.binding_code_ciphertext=None;self.db.commit()
        ready=self.client.get('/api/v1/devices?device_type=slave_cone&available_for_deployment=1',headers=self.headers).json()['devices']
        self.assertEqual(ready,[])
        packet=self.deployment_payload()
        response=self.client.post('/api/v1/deployments',headers=self.headers,json=packet)
        self.assertEqual((response.status_code,response.json()['error']['code']),(400,'binding_code_not_configured'))
        endpoint='/api/v1/gateway/devices/'+self.slave.device_code+'/binding-code'
        response=self.web.put(endpoint,headers=self.web_headers,json={'binding_code':'654321'})
        self.assertEqual(response.status_code,200,response.text)
        configured=self.client.get('/api/v1/devices?device_type=slave_cone&available_for_deployment=1',headers=self.headers).json()['devices']
        self.assertEqual(configured[0]['binding_code'],'654321')
        response=self.client.post('/api/v1/deployments',headers=self.headers,json=packet)
        self.assertEqual(response.status_code,201,response.text)
        rotation=self.web.put(endpoint,headers=self.web_headers,json={'binding_code':'different'})
        self.assertEqual((rotation.status_code,rotation.json()['error']['code']),(409,'device_occupied'))
        invalid=self.client.get('/api/v1/devices?device_type=cone',headers=self.headers)
        self.assertEqual(invalid.status_code,422)

    def test_new_app_link_evidence_keeps_all_controls_and_uses_reported_progress(self):
        from app.api.deployments import distance_progress
        self.prepare_cooperation()
        identity=self.app_deployment();route=self.start_app_deployment(identity)
        self.coop_poll(route,status='accepted',armed=True,moving=True,deployment_state='deploying',
            deployment_id=route['command_id'],task_revision=route['task_revision'],deployment_step=1,step_progress_percent=50)
        state=self.client.get('/api/v1/deployments/'+identity,headers=self.headers).json()
        member=state['devices'][0]
        self.assertEqual(member['traveledM'],0.3)
        self.assertTrue(member['traveledMAvailable'])
        self.assertEqual(member['traveledMSource'],'device_step_progress')
        self.assertIsInstance(member['startCommand']['sentAt'],int)
        self.assertIsInstance(member['startCommand']['ackedAt'],int)
        self.assertEqual(member['startCommand']['state'],'acked')
        self.assertEqual([step['type'] for step in state['chain']['steps']],['arm','start'])
        node={'targetM':0.6,'task_id':route['command_id'],'task_revision':2,'steps':[{'action':'forward','value':60}]}
        mismatch=distance_progress(node,{'deployment_id':route['command_id'],'task_revision':1,'deployment_step':1,'step_progress_percent':99})
        self.assertEqual(mismatch,(0,False,'not_available'))
        endpoint='/api/v1/deployments/'+identity+'/pause'
        response=self.client.post(endpoint,headers=self.headers,json={'commandId':'pause-evidence','reason':'核查'})
        self.assertEqual(response.status_code,202,response.text)
        pause=self.coop_poll()['command']
        self.coop_poll(pause,armed=True,moving=False,deployment_state='paused')
        response=self.client.post('/api/v1/deployments/'+identity+'/resume',headers=self.headers,json={'commandId':'resume-evidence','confirmed':True})
        self.assertEqual(response.status_code,202,response.text)
        resume=self.coop_poll()['command']
        self.coop_poll(resume,armed=True,moving=True,deployment_state='deploying')
        state=self.client.get('/api/v1/deployments/'+identity,headers=self.headers).json()
        self.assertEqual([step['type'] for step in state['chain']['steps']],['arm','start','pause','resume'])
        injection=self.client.post(endpoint,headers=self.headers,json={'commandId':'reject-extra','binding_code':'should-not-persist'})
        self.assertEqual(injection.status_code,400)

    def position_packet(self, device=None, **values):
        device = device or self.device
        return dict(sample_id='sample-' + secrets.token_hex(8), device_code=device.device_code,
                    device_type=device.device_type, coordinate_system='WGS84',
                    longitude=104.0668, latitude=30.5728,
                    recorded_at=gateway.utc().isoformat(), **values)

    def test_app_position_master_persists_real_fix_without_creating_device_online_or_control(self):
        self.bind()
        status = self.db.get(DeviceStatus, self.device.id)
        status.online_status = 'offline'
        self.db.commit()
        packet = self.position_packet()
        with patch.object(gateway.hub, 'publish') as broadcast, patch.object(gateway.hub, 'publish_to_user') as directed:
            response = self.client.post('/api/v1/device/position', headers=self.headers, json=packet)
        self.assertEqual(response.status_code, 201, response.text)
        value = response.json()
        self.assertEqual(value['position']['position']['coordinates'], [104.0668, 30.5728])
        self.assertTrue(value['current_position_updated'])
        self.assertFalse(value['duplicate'])
        self.assertEqual(value['current_status']['online_status'], 'offline')
        self.assertIsNone(value['current_status']['last_heartbeat_at'])
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertIsNone(self.db.get(GatewayDevice, self.device.id))
        self.assertEqual(self.db.scalar(select(func.count()).select_from(GatewayCommand).where(GatewayCommand.device_id == self.device.id)), 0)
        broadcast.assert_called_once()
        self.assertEqual(broadcast.call_args.args[0], 'device_position_updated')
        directed.assert_called_once()
        self.assertEqual(directed.call_args.args[:2], (self.user.id, 'device_position_updated'))
        web_status = self.web.get(f'/api/v1/devices/{self.device.id}/status', headers=self.web_headers).json()
        self.assertEqual(web_status['current_position']['coordinates'], [104.0668, 30.5728])
        history = self.web.get(f'/api/v1/devices/{self.device.id}/positions', headers=self.web_headers).json()
        self.assertEqual(history[0]['id'], value['position']['id'])
        app_status = self.client.get('/api/v1/device/status', params={'device_code': self.device.device_code}, headers=self.headers).json()
        self.assertEqual(app_status['position']['coordinate_system'], 'WGS84')
        self.assertEqual(app_status['gps']['lng'], 104.0668)
        self.assertFalse(app_status['online'])
        audit = self.db.scalar(select(OperationLog).where(OperationLog.action == 'app_position_reported', OperationLog.resource_id == self.device.id))
        self.assertEqual(audit.details['source'], 'app_relay')
        self.assertEqual(audit.actor_id, self.user.id)

    def test_app_position_slave_uses_master_membership_and_reaches_owner_and_device_set(self):
        self.prepare_cooperation(slave_online=False)
        state = self.db.get(GatewayDevice, self.device.id)
        before = (state.request_seq, state.command_seq, state.last_seen_at, json.dumps(state.status, sort_keys=True))
        packet = self.position_packet(self.slave)
        with patch.object(gateway.hub, 'publish_to_user') as directed:
            response = self.client.post('/api/v1/device/position', headers=self.headers, json=packet)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(directed.call_args.args[:2], (self.user.id, 'device_position_updated'))
        self.assertEqual(directed.call_args.kwargs['binding_id'], self.db.scalar(select(DeviceBinding.id).where(DeviceBinding.user_id == self.user.id, DeviceBinding.binding_status == 'active')))
        self.db.refresh(state)
        self.assertEqual((state.request_seq, state.command_seq, state.last_seen_at, json.dumps(state.status, sort_keys=True)), before)
        detail = self.client.get('/api/v1/devices/' + self.slave.device_code, headers=self.headers).json()
        self.assertEqual(detail['position']['longitude'], packet['longitude'])
        sets = self.client.get('/api/v1/device-sets', params={'master_code': self.device.device_code}, headers=self.headers).json()
        self.assertEqual(sets['slaves'][0]['position']['latitude'], packet['latitude'])
        self.assertIsNone(self.db.get(DeviceStatus, self.slave.id).last_heartbeat_at)
        self.assertIsNone(self.db.get(GatewayDevice, self.slave.id))

    def test_app_position_idempotency_conflicts_and_late_samples_do_not_rewind_current(self):
        self.bind()
        packet = self.position_packet()
        first = self.client.post('/api/v1/device/position', headers=self.headers, json=packet)
        self.assertEqual(first.status_code, 201, first.text)
        later = {**packet, 'sample_id': 'later', 'longitude': 104.07,
                 'recorded_at': (gateway.utc() + timedelta(seconds=1)).isoformat()}
        self.assertEqual(self.client.post('/api/v1/device/position', headers=self.headers, json=later).status_code, 201)
        with patch.object(gateway.hub, 'publish') as broadcast:
            retry = self.client.post('/api/v1/device/position', headers=self.headers, json=packet)
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertTrue(retry.json()['duplicate'])
        self.assertFalse(retry.json()['current_position_updated'])
        self.assertEqual(retry.json()['position']['id'], first.json()['position']['id'])
        self.assertEqual(retry.json()['current_status']['current_position']['coordinates'][0], 104.07)
        broadcast.assert_not_called()
        conflict = self.client.post('/api/v1/device/position', headers=self.headers, json={**packet, 'latitude': 31.0})
        self.assertEqual((conflict.status_code, conflict.json()['error']['code']), (409, 'position_sample_conflict'))
        old = {**packet, 'sample_id': 'historical', 'recorded_at': (gateway.utc() - timedelta(hours=1)).isoformat()}
        response = self.client.post('/api/v1/device/position', headers=self.headers, json=old)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertFalse(response.json()['current_position_updated'])
        self.assertEqual(self.db.scalar(select(func.count()).select_from(DevicePosition).where(DevicePosition.device_id == self.device.id)), 3)

    def test_app_position_requires_auth_binding_matching_type_and_current_slave_membership(self):
        path = '/api/v1/device/position'
        packet = self.position_packet()
        self.assertEqual(self.client.post(path, json=packet).status_code, 401)
        self.assertEqual(self.client.post(path, headers=self.web_headers, json=packet).status_code, 401)
        self.assertEqual(self.client.post(path, headers=self.headers, json=packet).status_code, 403)
        self.prepare_cooperation()
        self.assertEqual(self.client.post(path, headers=self.other_headers, json=packet).status_code, 403)
        self.assertEqual(self.client.post(path, headers=self.headers, json={**packet, 'device_type': 'slave_cone'}).status_code, 400)
        self.assertEqual(self.client.post(path, headers=self.headers, json={**packet, 'device_code': self.second.device_code}).status_code, 403)
        slave_packet = self.position_packet(self.slave)
        self.assertEqual(self.client.post(path, headers=self.headers, json=slave_packet).status_code, 201)
        self.coop_status['slaves'] = []
        self.coop_poll()
        self.assertEqual(self.client.post(path, headers=self.headers, json=slave_packet).status_code, 403)
        self.device.enabled = False
        self.db.commit()
        self.assertEqual(self.client.post(path, headers=self.headers, json=packet).status_code, 403)

    def test_app_position_gcj_conversion_future_and_invalid_data_are_atomic(self):
        from app.services.app_contract import coordinates
        self.bind()
        path = '/api/v1/device/position'
        original = (116.397128, 39.916527)
        longitude, latitude = coordinates(*original)
        packet = {**self.position_packet(), 'coordinate_system': 'GCJ-02', 'longitude': longitude,
                  'latitude': latitude, 'position_accuracy': 2.0, 'speed': 0.4, 'heading': 90.0}
        response = self.client.post(path, headers=self.headers, json=packet)
        self.assertEqual(response.status_code, 201, response.text)
        stored = response.json()['position']['position']['coordinates']
        for actual, expected in zip(stored, original):
            self.assertAlmostEqual(actual, expected, places=8)
        for change, expected in [({'latitude': '30.5'}, 400), ({'longitude': 181}, 400),
                                 ({'recorded_at': '2026-12-10T12:00:00'}, 400),
                                 ({'recorded_at': (gateway.utc() + timedelta(minutes=6)).isoformat()}, 422),
                                 ({'online': True}, 400), ({'source': 'phone'}, 400)]:
            invalid = self.client.post(path, headers=self.headers, json={**packet, 'sample_id': secrets.token_hex(8), **change})
            self.assertEqual(invalid.status_code, expected, invalid.text)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(DevicePosition).where(DevicePosition.device_id == self.device.id)), 1)

    def test_app_position_does_not_replace_newer_firmware_fix_and_survives_null_location(self):
        self.bind()
        packet = self.position_packet()
        self.assertEqual(self.client.post('/api/v1/device/position', headers=self.headers, json=packet).status_code, 201)
        self.connect()
        status = self.client.get('/api/v1/device/status', params={'device_code': self.device.device_code}, headers=self.headers).json()
        self.assertEqual(status['gps']['lng'], packet['longitude'])
        firmware_time = gateway.utc() + timedelta(seconds=1)
        location = dict(latitude=31.0, longitude=105.0, recorded_at=firmware_time.isoformat(), fix_age_ms=0)
        self.exchange(self.status(location=location))
        late = {**packet, 'sample_id': 'late-after-firmware'}
        response = self.client.post('/api/v1/device/position', headers=self.headers, json=late)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertFalse(response.json()['current_position_updated'])
        self.assertEqual(response.json()['current_status']['current_position']['coordinates'], [105.0, 31.0])
        self.assertEqual(self.client.get('/api/v1/device/status', params={'device_code': self.device.device_code}, headers=self.headers).json()['gps']['lng'], 105.0)

    def test_app_position_commit_failure_rolls_back_without_success_notifications(self):
        self.bind()
        packet = self.position_packet()
        with patch.object(self.db, 'commit', side_effect=RuntimeError('fixture commit failed')), \
                patch.object(gateway.hub, 'publish') as broadcast, \
                patch.object(gateway.hub, 'publish_to_user') as directed:
            response = self.client.post('/api/v1/device/position', headers=self.headers, json=packet)
        self.assertEqual(response.status_code, 500)
        broadcast.assert_not_called()
        directed.assert_not_called()
        self.assertEqual(self.db.scalar(select(func.count()).select_from(DevicePosition).where(DevicePosition.device_id == self.device.id)), 0)

    def test_app_position_active_cone_membership_without_gateway_and_foreign_reservation(self):
        from app.models import ConeOperation, ConeOperationDevice
        self.bind()
        slave = Device(device_code='POS-S-' + secrets.token_hex(6), device_type='slave_cone', name='位置成员', enabled=True)
        event = Event(event_code='POS-E-' + secrets.token_hex(6), event_type='road_maintenance', title='位置测试',
                      location='SRID=4326;POINT(104 30)', event_status='pending')
        self.db.add_all([slave, event]); self.db.flush()
        operation = ConeOperation(operation_code='POS-O-' + secrets.token_hex(6), name='位置作业',
                                  event_id=event.id, master_device_id=self.device.id, operation_status='created')
        self.db.add(operation); self.db.flush()
        member = ConeOperationDevice(operation_id=operation.id, operation_status='created', master_device_id=self.device.id,
                                      device_id=slave.id, role='slave', sequence_no=1)
        self.db.add(member); self.db.commit()
        packet = self.position_packet(slave)
        response = self.client.post('/api/v1/device/position', headers=self.headers, json=packet)
        self.assertEqual(response.status_code, 201, response.text)
        operation.master_device_id = self.second.id
        self.db.commit()
        response = self.client.post('/api/v1/device/position', headers=self.headers, json=packet)
        self.assertEqual((response.status_code, response.json()['error']['code']), (403, 'slave_not_owned'))
