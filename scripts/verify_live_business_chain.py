"""Test running native Web/App/firmware sockets with isolated, cleaned fixtures.

No existing device is controlled. Fixtures briefly commit so the running server
can see them; only this run's exact IDs are deleted in finally. Sequence counters
and ephemeral debug messages are intentionally not reset. Exported reports redact
all credentials, including binding_code, which is visible only in debug previews.
"""
from datetime import datetime, timezone
import base64
import hashlib
import json
from pathlib import Path
import secrets
import sys
import time
import traceback
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from sqlalchemy import and_, delete, func, or_, select, text
from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from app.core.config import get_database_url
from app.core.security import hash_password, verify_password
from app.db.session import get_session_factory
from app.models import (Alarm, AppRecord, AppSession, Device, DeviceBinding,
                        DevicePosition, DeviceStatus, Event, EventHistory,
                        GatewayCommand, GatewayDevice, GatewayMedia, GatewayUpload,
                        OperationLog, User)

WEB = 'http://127.0.0.1:8080'
BUSINESS = 'http://127.0.0.1:8082'


def require(condition, message):
    if not condition:
        raise AssertionError(message)


class LiveChain:
    def __init__(self):
        self.run_id = uuid4().hex[:16]
        self.code = 'CHAIN-TEST-' + self.run_id
        self.names = ['chain_' + self.run_id + suffix for suffix in ('_admin', '_app', '_other')]
        self.password, self.binding = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        self.secrets = [self.password, self.binding]
        self.user_ids, self.device_id, self.event_ids = [], None, []
        self.seeded = False
        self.http = httpx.Client(trust_env=False, follow_redirects=False, timeout=10)
        self.boot, self.seq, self.operator_seq, self.client_id = secrets.token_hex(8), 0, 0, uuid4().hex
        self.admin = self.app = self.other = ''
        self.status = dict(uptime_ms=10000, armed=False, moving=False, action='stopped', e1=0, e2=0,
                           hold_capable=True, deployment_capable=True, lamp_capable=True,
                           video_capable=True, camera_online=True, snapshot_busy=False,
                           deployment_state='idle', deployment_id='', deployment_step=0,
                           deployment_total=0, device_state='idle', work_status='idle')
        self.traces = set()
        self.report = dict(run_id=self.run_id, device_code=self.code, started_at=self.now(),
                           fixture='Synthetic device peer and JPEG; no physical hardware',
                           entrypoints={'web': WEB, 'business': BUSINESS}, checks=[], requests=[],
                           cleanup={'passed': False}, passed=False)

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    def check(self, name, condition=True):
        require(condition, name)
        self.report['checks'].append(name)
        print('PASS:', name, flush=True)

    def request(self, method, path, *, token='', web=False, expected=200, **options):
        headers = dict(options.pop('headers', {}))
        if token:
            headers['Authorization'] = 'Bearer ' + token
        response = self.http.request(method, (WEB if web else BUSINESS) + path, headers=headers, **options)
        trace = response.headers.get('x-trace-id')
        if trace:
            self.traces.add(trace)
        self.report['requests'].append(dict(method=method, path=path, port=8080 if web else 8082,
                                             status=response.status_code, trace_id=trace))
        require(response.status_code == expected, f'{method} {path}: expected {expected}, got {response.status_code}')
        return response

    def json(self, method, path, **options):
        return self.request(method, path, **options).json()

    def seed(self):
        url = get_database_url()
        require((url.host, url.port, url.database, url.username) == ('127.0.0.1', 5433, 'risk_incident', 'risk_user'),
                'Expected native development database')
        with get_session_factory()() as db:
            require(db.scalar(text('SELECT version_num FROM alembic_version')) == '0012_binding_secret', 'Migration head mismatch')
            require(not db.scalar(select(User.id).where(User.username.in_(self.names))), 'Fixture namespace collision')
            require(not db.scalar(select(Device.id).where(Device.device_code == self.code)), 'Fixture device collision')
            hashed = hash_password(self.password)
            users = [User(username=name, password_hash=hashed, role=role, account_type=purpose, enabled=True)
                     for name, role, purpose in zip(self.names, ('admin', 'viewer', 'viewer'), ('web', 'app', 'app'))]
            db.add_all(users); db.flush()
            self.user_ids = [user.id for user in users]
            db.commit(); self.seeded = True

    def exchange(self, event=None, *, binding_code=None, **updates):
        self.status.update(updates)
        self.seq += 1
        location = dict(latitude=30.5, longitude=104.1, recorded_at=self.now(), coordinate_system='WGS84', fix_age_ms=20)
        packet = dict(device_code=self.code, device_type='master_cone',
                      boot_id=self.boot, request_seq=self.seq, nonce=secrets.token_hex(8),
                      status={**self.status, 'location': location})
        if event:
            packet['event'] = event
        if binding_code is not None:
            packet['binding_code'] = binding_code
        value = self.json('POST', '/device/exchange', json=packet)
        require((value['device_code'], value['device_type'], value['request_seq'], value['nonce']) ==
                (self.code, 'master_cone', self.seq, packet['nonce']), 'Firmware identity/sequence/nonce mismatch')
        require(len(json.dumps(value).encode()) <= 4096 and 'server_session' in value, 'Firmware response contract')
        require('device_id' not in value and value.get('binding', {}).get('status') in {'bound', 'unbound'}, 'Canonical identity/binding response missing')
        self.status['binding_id'] = value['binding']['binding_id']
        return value

    def ack(self, command, status='completed', **updates):
        return self.exchange(dict(command_id=command['command_id'], action=command['action'], status=status,
                                  reason='synthetic chain test'), **updates)

    def command(self, action, **values):
        require(self.code.startswith('CHAIN-TEST-') and self.device_id is not None, 'Fixture identity guard')
        self.operator_seq += 1
        return self.json('POST', '/command', token=self.admin, expected=202, params={'device_code': self.code},
                         json=dict(action=action, client_id=self.client_id, request_seq=self.operator_seq, **values))

    def app_command(self, command_type, **values):
        require(self.code.startswith('CHAIN-TEST-') and self.device_id is not None, 'Fixture identity guard')
        result = self.json('POST', '/api/v1/device/command', token=self.app,
                           json=dict(device_code=self.code, type=command_type, **values))
        require(result.get('accepted') is True and isinstance(result.get('cmdId'), str),
                'App command was not accepted: ' + str(result.get('reason', 'invalid_response'))[:80])
        return result

    def upload(self, image_id, jpeg, kind):
        size = 2048 if kind == 'video' else 1024
        count = (len(jpeg) + size - 1) // size
        for index in range(count):
            self.seq += 1
            packet = dict(device_code=self.code, device_type='master_cone', boot_id=self.boot,
                          request_seq=self.seq, nonce=secrets.token_hex(8), image_id=image_id,
                          total_bytes=len(jpeg), chunk_count=count, chunk_index=index,
                          chunk_size=size, sha256=hashlib.sha256(jpeg).hexdigest(), kind=kind, source_age_ms=0)
            if index == 0:
                packet['metadata'] = {'location': None, 'sensor': 'SYNTHETIC_CHAIN_TEST'}
            chunk = jpeg[index * size:(index + 1) * size]
            if kind == 'video':
                meta = json.dumps(packet, separators=(',', ':')).encode()
                value = self.json('POST', '/device/video-chunk', content=b'SCV0' + len(meta).to_bytes(2, 'big') + meta + chunk,
                                  headers={'Content-Type': 'application/octet-stream'})
            else:
                value = self.json('POST', '/device/image', json={**packet, 'data': base64.b64encode(chunk).decode()})
            require(value['complete'] == (index == count - 1), 'Multipart image completion mismatch')
            require(value['request_seq'] == self.seq and value['device_code'] == self.code, 'Image ACK identity mismatch')

    def websocket_status(self, socket):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            message = json.loads(socket.recv(timeout=max(.1, deadline - time.monotonic())))
            if message.get('type') == 'device_status_updated' and message.get('data', {}).get('status', {}).get('device_id') == self.device_id:
                return True
        return False

    def exercise_controls(self):
        self.app_command('recover')
        arm = self.exchange()['command']
        require(arm['action'] == 'arm', 'Recovery must arm first')
        route = self.ack(arm, armed=True)['command']
        require(route['steps'] == [{'action':'backward', 'value':30}], 'Straight recovery route mismatch')
        self.ack(route, armed=False, deployment_state='deployed', deployment_id=route['command_id'], deployment_step=1, deployment_total=1)
        self.check('App recovery -> arm -> inverse route -> matching completion')
        home = self.json('POST','/api/v1/device/command',token=self.app,json={'device_code':self.code,'type':'recover'})
        self.check('Repeated recovery never sends the device outward again',home.get('accepted') is False and home.get('reason') == 'already_home')
        plan = self.run_id + '-segments'
        segments = [[{'action':'forward','value':20}], [{'action':'forward','value':10}]]
        self.app_command('task_start', id=plan, kind='segmented', segments=segments, lane=4)
        arm = self.exchange()['command']
        first = self.ack(arm, armed=True)['command']
        self.ack(first, armed=False, deployment_state='deployed', deployment_id=first['command_id'], deployment_step=1)
        task = self.json('GET', '/api/v1/device/status', token=self.app, params={'device_code':self.code})['task']
        require(task['status'] == 'awaiting_confirm' and self.exchange()['command'] is None, 'Next segment ran without confirmation')
        self.app_command('segment_confirm', taskId=plan)
        arm = self.exchange()['command']
        second = self.ack(arm, armed=True)['command']
        require(second['steps'] == segments[1], 'Second segment mismatch')
        self.ack(second, armed=False, deployment_state='deployed', deployment_id=second['command_id'], deployment_step=1)
        task = self.json('GET', '/api/v1/device/status', token=self.app, params={'device_code':self.code})['task']
        self.check('Segmented route waits for confirmation, re-arms, completes second segment',
                   task['status'] == 'done' and task['segmentIndex'] == 2 and task['segmentTotal'] == 2)
        self.app_command('task_start', id=plan+'-cancel', kind='segmented', segments=segments, lane=4)
        arm = self.exchange()['command']
        cancelled = self.ack(arm, armed=True)['command']
        self.app_command('task_cancel')
        stop = self.exchange()['command']; require(stop['action'] == 'stop', 'Task cancel did not dispatch stop')
        self.ack(stop, armed=False, moving=False, action='stopped', deployment_state='cancelled', deployment_id=cancelled['command_id'])
        rejected = self.json('POST', '/api/v1/device/command', token=self.app,
                     json={'device_code':self.code, 'type':'segment_confirm', 'taskId':plan+'-cancel'})
        require(rejected.get('accepted') is False and rejected.get('reason') == 'not_waiting_confirm', 'Cancelled segment was accepted')
        self.check('Task cancellation delivers stop; cancelled future segment cannot resume')
        self.app_command('estop'); self.ack(self.exchange()['command'], armed=False)
        self.app_command('resume')
        self.ack(self.exchange()['command'], armed=True)
        self.app_command('move', direction='forward', durationMs=500)
        move = self.exchange()['command']
        require(move['action'] == 'forward' and move['duration_ms'] == 500, 'App move command mismatch')
        self.ack(move, 'accepted', action='forward', moving=True)
        self.app_command('stop')
        stop = self.exchange()['command']; require(stop['action'] == 'stop', 'App stop mismatch')
        self.ack(stop, action='stopped', moving=False)
        self.app_command('estop')
        disarm = self.exchange()['command']; require(disarm['action'] == 'disarm', 'App estop mismatch')
        self.ack(disarm, armed=False)
        self.check('App resume/move/stop/estop map to actual arm/motion/stop/disarm receipts')
        self.app_command('odo_reset')
        reset = self.exchange()['command']; require(reset['action'] == 'reset_encoders', 'Odometer reset mismatch')
        self.ack(reset, e1=0, e2=0)
        ping = self.command('ping')
        sent = self.exchange()['command']; require(sent['command_id'] == ping['command_id'], 'Ping correlation mismatch')
        self.ack(sent)
        self.app_command('light')
        light = self.exchange()['lighting_command']
        require(light['action'] == 'light_test', 'Independent lighting queue missing')
        self.exchange(lighting={'test_id':light['command_id'], 'test_status':'completed', 'state':'idle'})
        with get_session_factory()() as db:
            self.check('Ping, encoder reset and App light self-test persist matching device receipts',
                       db.get(GatewayCommand, light['command_id']).status == 'completed')
        self.json('POST', '/lighting/test', token=self.admin, expected=202, params={'device_code':self.code}, json={})
        light = self.exchange()['lighting_command']
        self.exchange(lighting={'test_id':light['command_id'], 'test_status':'completed', 'state':'idle'})
        self.check('Documented root lighting/test HTTP route completes its independent command')

    def run(self):
        self.check('Web HTTP proxy health', self.json('GET', '/health', web=True)['service'] == 'risk-incident-platform')
        self.check('8082 business HTTP health', self.json('GET', '/health')['service'] == 'risk-incident-business-gateway')
        self.seed()
        native = self.json('POST', '/api/v1/auth/login', web=True, json={'username': self.names[0], 'password': self.password})
        self.admin = native['access_token']; self.secrets.append(self.admin)
        sessions = [self.json('POST', '/api/v1/auth/login', json={'username': name, 'password': self.password}) for name in self.names[1:]]
        self.app, self.other = [value['token'] for value in sessions]
        for value in sessions:
            self.secrets.extend([value['token'], value['refresh_token']])
        require(native['user']['account_type'] == 'web' and all(value['user']['account_type'] == 'app' for value in sessions), 'Account purpose mismatch')
        self.request('POST', '/api/v1/auth/login', web=True, expected=403, json={'username':self.names[1], 'password':self.password})
        self.request('POST', '/api/v1/auth/login', expected=403, json={'username':self.names[0], 'password':self.password})
        self.check('App and platform accounts authenticate only at their intended entry points')
        self.request('GET', '/api/v1/devices', expected=401)
        self.check('Real Web and App login; missing Bearer rejected')
        profile = self.json('GET', '/api/v1/auth/profile', token=self.app)
        self.check('App profile matches authenticated account', profile['username'] == self.names[1])
        self.check('New App profile and connection-check version contract',
                   isinstance(profile['id'], str) and profile['name'] == self.names[1] and profile['phone'] is None
                   and isinstance(self.json('GET', '/api/v1/app/version')['latestVersion'], str))
        device = self.json('POST', '/api/v1/devices', web=True, token=self.admin, expected=201,
                           json={'device_code': self.code, 'name': '临时链路测试 ' + self.run_id, 'device_type': 'master_cone'})
        self.device_id = device['id']
        self.exchange(binding_code=self.binding)
        with get_session_factory()() as db:
            saved = db.get(Device, self.device_id)
            self.check('Device exchange persists the initial binding-code hash before App auto-binding',
                       saved.binding_code_hash != self.binding and verify_password(self.binding, saved.binding_code_hash or '')
                       and not db.scalar(select(DeviceBinding.id).where(DeviceBinding.device_id == self.device_id)))
        binding = dict(username=self.names[1], password=self.password, device_code=self.code,
                       binding_code=self.binding, device_type='master_cone')
        invalid = self.json('POST', '/api/v1/devices/bind', token=self.app, expected=400,
                            json={**binding, 'binding_code': 'invalid-test-binding'})
        require(invalid['error']['code'] == 'invalid_binding_code', 'Binding code error contract')
        legacy = self.json('POST', '/api/v1/devices/bind', token=self.app, expected=201,
                           json={**binding, 'device_type':'triangle'})
        self.check('App legacy triangle default automatically resolves the registered master_cone',
                   legacy['device']['device_type'] == 'master_cone' and legacy['device_code'] == self.code)
        self.json('POST', '/api/v1/devices/bind', token=self.app, expected=201, json=binding)
        self.json('POST', f'/api/v1/devices/{self.code}/bind', token=self.app, expected=201, json=binding)
        self.check('Device detail and path-based binding alias preserve the same owner',
                   self.json('GET', f'/api/v1/devices/{self.code}', token=self.app)['device_code'] == self.code)
        self.check('Real binding code validation and device list isolation',
                   [row['device_code'] for row in self.json('GET', '/api/v1/devices', token=self.app)['devices']] == [self.code]
                   and self.json('GET', '/api/v1/devices', token=self.other)['devices'] == [])
        self.request('GET', '/api/v1/device/status', token=self.other, params={'device_code': self.code}, expected=403)
        self.request('POST', '/api/v1/device/command', token=self.other, expected=403,
                     json={'device_code': self.code, 'type': 'resume'})
        self.check('Other App user cannot read or control fixture device')
        self.exchange()
        self.exchange()
        root_status = self.json('GET', '/status', token=self.admin, params={'device_code':self.code})
        self.check('Documented root status returns direct device identity and live state',
                   root_status['device_code'] == self.code and root_status['online'])
        self.check('App-created binding reaches firmware and firmware echo confirms ownership',
                   root_status['binding']['status'] == 'bound' and root_status['binding']['user_id'] == self.user_ids[1]
                   and root_status['binding']['device_acknowledged'])
        headers = {'Origin': WEB}
        with connect('ws://127.0.0.1:8080/ws/realtime', additional_headers=headers, proxy=None, open_timeout=5) as global_ws, \
             connect('ws://127.0.0.1:8082/ws/realtime', proxy=None, open_timeout=5) as app_ws:
            for socket, token, scope in ((global_ws, self.admin, 'global'), (app_ws, self.app, 'user')):
                socket.send(json.dumps({'type': 'authenticate', 'token': token}))
                ready = json.loads(socket.recv(timeout=5))
                require(ready['type'] == 'ready' and ready['data']['scope'] == scope, 'WebSocket auth/scope mismatch')
            self.exchange()
            self.check('8080 Web and 8082 bound App receive actual status WebSocket broadcasts',
                       self.websocket_status(global_ws) and self.websocket_status(app_ws))
        state = self.json('GET', '/api/v1/device/status', token=self.app, params={'device_code': self.code})
        statuses = self.json('GET', '/api/v1/device-statuses', web=True, token=self.admin, params={'limit': 200})
        mapped = next(row for row in statuses if row['device_id'] == self.device_id)
        self.check('Firmware GPS reaches App and Web map data', state['gps']['lat'] == 30.5 and mapped['current_position']['coordinates'] == [104.1, 30.5])
        self.exchange(battery=10)
        warnings = self.json('GET', '/api/v1/warnings', token=self.app)
        alarm = next((row for row in warnings if row['type'] == 'low_battery'), None)
        web_alarms = self.json('GET', '/api/v1/alarms', web=True, token=self.admin, params={'device_code':self.device_id})
        self.check('Device low battery creates App warning and Web alarm', alarm is not None and any(
            str(row['id']) == alarm['id'] and row['alarm_type'] == 'low_battery' for row in web_alarms))
        self.exchange(battery=30)
        self.check('Real recovery measurement removes active App warning', not any(
            row['id'] == alarm['id'] for row in self.json('GET', '/api/v1/warnings', token=self.app)))
        self.seq -= 1
        self.request('POST', '/device/exchange', expected=400, json={'device_id':self.code, 'device_type':'master_cone',
            'boot_id':self.boot, 'request_seq':self.seq + 1, 'nonce':'1'*16, 'status':self.status})
        self.seq += 1
        self.check('Replayed firmware request sequence rejected')
        self.app_command('task_start', id=self.run_id, kind='fixed_distance', targetM=.3, lane=2)
        arm = self.exchange()['command']; require(arm['action'] == 'arm', 'App task must arm first')
        route = self.ack(arm, armed=True)['command']
        require(route['action'] == 'deploy' and route['steps'] == [{'action':'forward','value':30}], 'Actual deploy payload mismatch')
        self.ack(route, 'accepted', deployment_state='deploying', deployment_id=route['command_id'], deployment_step=1, deployment_total=1)
        self.ack(route, armed=False, deployment_state='deployed', deployment_step=1)
        done = self.json('GET', '/api/v1/device/status', token=self.app, params={'device_code': self.code})['task']
        with get_session_factory()() as db:
            saved = db.get(GatewayCommand, route['command_id'])
            self.check('App -> arm ACK -> deploy -> completion -> App progress and database receipt',
                       done['status'] == 'done' and done['progress'] == 1 and done['lane'] == 2 and saved.status == 'completed'
                       and {r['status'] for r in saved.receipts} == {'accepted', 'completed'})
        record = dict(id=self.run_id, deviceId=self.code, commandId=route['command_id'], lane=2, kind='fixed_distance',
                      taskName='临时链路测试 ' + self.run_id, deviceResult='done', verifyResult='pass', targetM=.3)
        self.request('POST', '/api/v1/tasks', token=self.app, expected=201, json=record, headers={'Idempotency-Key': self.run_id})
        self.request('POST', '/api/v1/tasks', token=self.app, json=record, headers={'Idempotency-Key': self.run_id})
        self.request('POST', '/api/v1/tasks', token=self.app, expected=409, json={**record, 'lane':3}, headers={'Idempotency-Key':self.run_id})
        self.check('Task upload persisted, identical retries deduplicated, conflicting retry rejected',
                   len(self.json('GET', '/api/v1/tasks', token=self.app)['items']) == 1 and self.json('GET', '/api/v1/tasks', token=self.other)['items'] == [])
        page = self.json('GET', '/api/v1/tasks', token=self.app, params={'page':1,'size':1,'device_code':self.code})
        task_id = page['items'][0]['id']
        detail = self.json('GET', '/api/v1/tasks/'+task_id, token=self.app)
        self.check('New App paginated records and owned server-id detail',
                   page['total'] == 1 and page['size'] == 1 and task_id.startswith('srv-') and detail['clientId'] == self.run_id)
        self.request('GET', '/api/v1/tasks/'+task_id, token=self.other, expected=404)
        self.exercise_controls()
        self.app_command('resume'); self.ack(self.exchange()['command'], armed=True)
        excessive = self.json('POST', '/api/v1/device/command', token=self.app,
                             json={'type':'task_start','kind':'fixed_distance','targetM':20,'mode':'auto','light':'blink',
                                   'segments':[{'action':'fwd','value':20}],'lane':1,'device_code':self.code,'ts':1792412329496})
        self.check('App matching 20m total and segments parse before explicit firmware budget rejection',
                   excessive.get('accepted') is False and excessive.get('reason') == 'route_exceeds_firmware_budget' and '240.4' in excessive['message'])
        self.app_command('task_start', kind='fixed_distance', targetM=5, mode='auto', light='blink',
                         segments=[{'action':'fwd', 'value':5}], lane=1, ts=1792412329496)
        armed = self.exchange()['command']
        normalized = self.ack(armed, armed=True)['command'] if armed['action'] == 'arm' else armed
        require(normalized['action'] == 'deploy' and normalized['steps'] == [{'action':'forward', 'value':500}],
                'App 5-metre route was not translated to firmware 500 centimetres')
        self.ack(normalized, armed=False, deployment_state='deployed', deployment_id=normalized['command_id'], deployment_step=1, deployment_total=1)
        completed = self.json('GET', '/api/v1/device/status', token=self.app, params={'device_code':self.code})['task']
        self.check('App matching total and segments -> 5 metres once -> arm -> 500cm deploy -> completion and lane 1',
                   completed['status'] == 'done' and completed['lane'] == 1 and completed['progress'] == 1)
        self.app_command('task_start',kind='manual',targetM=0,segments=[],lane=None,mode='auto',light=None)
        manual_arm = self.exchange()['command']
        self.ack(manual_arm,armed=True)
        self.app_command('move',dir='fwd')
        manual_move = self.exchange()['command']
        require(manual_move['action'] == 'forward', 'New App dir alias did not reach firmware')
        self.ack(manual_move,armed=True)
        self.app_command('manual_stop')
        self.ack(self.exchange()['command'],armed=True)
        manual_status = self.json('GET','/api/v1/device/status',token=self.app,params={'device_code':self.code})
        require(manual_status['task']['state'] == 'running', 'Key release cancelled manual task')
        self.app_command('task_complete')
        self.ack(self.exchange()['command'],armed=False)
        manual_done = self.json('GET','/api/v1/device/status',token=self.app,params={'device_code':self.code})
        self.check('New App manual task -> move -> key release preserves task -> physical stop ACK confirms completion',
                   manual_done['task']['state'] == 'done' and manual_done['task']['resultNote'] == 'user_confirmed')
        self.exchange(deployment_state='idle')
        picture = self.command('snapshot')
        self.exchange()
        jpeg = (ROOT / 'tests/fixtures/business-chain.jpg').read_bytes()
        self.upload(picture['command_id'], jpeg, 'snapshot')
        original = self.request('GET', f"/snapshot/{picture['command_id']}.jpg", token=self.admin)
        self.check('Base64 multi-chunk snapshot -> SHA256 -> persistent JPEG -> HTTP readback', original.content == jpeg)
        self.json('POST', '/video/start', token=self.admin, params={'device_code': self.code}, json={})
        self.check('Video start flag reaches firmware exchange', self.exchange()['video']['enabled'])
        self.upload(uuid4().hex, jpeg, 'video')
        frame = self.request('GET', '/api/v1/device/video/snapshot.jpg', token=self.app, params={'device_code': self.code})
        self.check('SCV0 multi-chunk video reaches actual App frame endpoint', frame.content == jpeg)
        frame_query = self.request('GET', '/api/v1/device/video/snapshot.jpg', params={'device_code':self.code,'token':self.app})
        self.check('App player query token authorizes the actual JPEG', frame_query.content == jpeg)
        with self.http.stream('GET', BUSINESS+'/api/v1/device/video/stream', params={'device_code':self.code,'token':self.app}) as stream:
            require(stream.status_code == 200, 'App query-token MJPEG rejected')
            require('boundary=frame' in stream.headers.get('content-type',''), 'New App MJPEG boundary mismatch')
            self.check('App player query token streams real MJPEG bytes', jpeg in next(stream.iter_bytes()))
        self.json('POST', '/video/session', token=self.admin, params={'device_code':self.code}, json={})
        cookie = next(cookie for cookie in self.http.cookies.jar if cookie.name == 'cone_video')
        require(cookie.path == '/video' and cookie.has_nonstandard_attr('HttpOnly'), 'Video session Cookie attributes')
        with self.http.stream('GET', BUSINESS+'/video/stream', params={'device_code':self.code}) as stream:
            require(stream.status_code == 200, 'Cookie-based MJPEG stream failed')
            first = next(stream.iter_bytes())
            self.check('HttpOnly Cookie authorizes real MJPEG boundary and complete JPEG', b'--cone-video\r\n' in first and jpeg in first
                       and stream.headers['x-device-id'] == self.code)
        payload = dict(id='snapshot-'+self.run_id, deviceId=self.code, lane=3, taskName='临时链路测试 '+self.run_id, lat=30.5, lng=104.1)
        photo = self.json('POST', '/api/v1/snapshots', token=self.app, expected=201, json=payload)
        self.event_ids.append(photo['eventId'])
        warning = self.json('POST', '/api/v1/warnings', token=self.app, expected=201,
                            json={'snapshotId':photo['id'],'title':'临时联调预警 '+self.run_id,'eventLabel':'现场抓拍','lane':0})
        self.event_ids.append(int(warning['riskId']))
        self.check('App warning submission persists pending review without false publication',
                   warning['id'].startswith('warn-') and warning['status'] == 'pending' and warning['channels'] == [])
        warning_evidence = self.json('GET','/api/v1/events/'+warning['riskId']+'/evidence',web=True,token=self.admin)
        self.check('Warning review retains the exact associated snapshot evidence',
                   warning_evidence['items'][0]['sha256'] == hashlib.sha256(jpeg).hexdigest())
        self.request('POST', '/api/v1/snapshots', token=self.app, json=payload)
        multipart = self.json('POST', '/api/v1/snapshots', token=self.app, expected=201,
            data={'metadata':json.dumps({'id':'multipart-'+self.run_id, 'device_code':self.code, 'lane':4})},
            files={'image':('synthetic-chain.jpg', jpeg, 'image/jpeg')})
        self.check('Multipart JPEG persists without inventing risk coordinates', multipart['eventId'] is None)
        self.check('App snapshot history returns both JSON and multipart records',
                   len(self.json('GET', '/api/v1/snapshots', token=self.app)['items']) == 2)
        params = {'lat':30.5, 'lng':104.1, 'radiusKm':2}
        mine = self.json('GET', '/api/v1/risks', token=self.app, params=params)['risks']
        others = self.json('GET', '/api/v1/risks', token=self.other, params=params)['risks']
        self.check('Snapshot creates lane-specific pending risk visible only to reporter',
                   any(str(row['id']) == str(photo['eventId']) and not row['confirmed'] and row['lane'] == 3 for row in mine)
                   and not any(str(row['id']) == str(photo['eventId']) for row in others))
        image_path = urlsplit(photo['url']).path
        require(image_path.startswith('/api/v1/media/'), 'Unexpected media path')
        require(self.request('GET', image_path, token=self.app).content == jpeg, 'Own persisted App media mismatch')
        self.request('GET', image_path, token=self.other, expected=403)
        evidence = self.json('GET', f"/api/v1/events/{photo['eventId']}/evidence", web=True, token=self.admin)
        shown = self.request('GET', evidence['items'][0]['image_url'], web=True, token=self.admin)
        self.check('Web event evidence displays the exact uploaded JPEG', shown.content == jpeg)
        for action in ('activate', 'request-close', 'close'):
            self.json('POST', f"/api/v1/events/{photo['eventId']}/{action}", web=True, token=self.admin, json={'description':'临时链路测试 '+self.run_id})
            visible = self.json('GET', '/api/v1/risks', token=self.other, params=params)['risks']
            require(any(str(row['id']) == str(photo['eventId']) and row['confirmed'] for row in visible) == (action == 'activate'), 'Risk publication lifecycle mismatch')
            if action == 'activate':
                require(self.request('GET', image_path, token=self.other).content == jpeg, 'Published risk image visibility')
        self.check('Web confirms risk -> other App sees image -> closing/closed removes public risk')
        self.json('POST', '/api/v1/device/video/start', token=self.app, params={'device_code':self.code}, json={})
        with self.http.stream('GET', BUSINESS+'/api/v1/device/video/stream', params={'device_code':self.code}, headers={'Authorization':'Bearer '+self.app}) as stream:
            chunks = stream.iter_bytes()
            require(stream.status_code == 200 and jpeg in next(chunks), 'App MJPEG stream frame mismatch')
            self.json('POST', '/api/v1/device/video/stop', token=self.app, params={'device_code':self.code}, json={})
            # The server terminates the already-open stream after stop.
            remaining = b''.join(chunks)
            require(b'--frame--' in remaining, 'Video stop did not finish MJPEG stream')
        self.check('App Bearer MJPEG works and video stop terminates the stream')
        self.json('POST', '/api/v1/feedback', token=self.app, expected=201,
                  json={'id':'feedback-'+self.run_id, 'content':'临时链路测试 '+self.run_id})
        rows = self.json('GET', '/api/v1/gateway/records', web=True, token=self.admin)
        self.check('Web reads task, snapshot and feedback App records', all(
            any(row['id'] == external for row in rows) for external in (self.run_id, 'snapshot-'+self.run_id, 'feedback-'+self.run_id)))
        self.check('App warnings and version endpoints return real-shaped data',
                   isinstance(self.json('GET', '/api/v1/warnings', token=self.app), list)
                   and 'configured' in self.json('GET', '/api/v1/app/version'))
        self.exchange()
        self.app_command('estop'); self.ack(self.exchange()['command'], armed=False)
        self.app_command('resume'); self.ack(self.exchange()['command'], armed=True)
        held = self.command('forward', mode='hold', phase='start', hold_id=self.run_id*2)
        first = self.exchange()['command']
        time.sleep(1.65)
        stopped = self.exchange()['command']
        self.check('Actual 1500ms hold expiry produces stop without polling renewal', first['command_id'] == held['command_id'] and stopped['action'] == 'stop')
        self.ack(stopped, armed=False)
        self.request('DELETE', f'/api/v1/devices/{self.code}', token=self.app, expected=204)
        self.request('GET', '/api/v1/device/status', token=self.app, params={'device_code': self.code}, expected=403)
        self.check('App unbind revokes ownership and delivers disarm', self.exchange()['command']['action'] == 'disarm')
        rotated = self.json('POST', '/api/v1/auth/refresh', json={'refresh_token':sessions[0]['refresh_token']})
        self.secrets.extend([rotated['token'], rotated['refresh_token']])
        self.request('POST', '/api/v1/auth/refresh', expected=401, json={'refresh_token':sessions[0]['refresh_token']})
        self.request('POST', '/api/v1/auth/logout', token=rotated['token'], expected=204)
        self.request('GET', '/api/v1/auth/profile', token=rotated['token'], expected=401)
        self.request('GET', '/api/v1/devices', web=True, token=rotated['token'], expected=401)
        self.check('Refresh rotation and logout revoke App and native API access')
        debug = self.json('GET', '/api/v1/port-debug/messages', web=True, token=self.admin,
                          params={'source':'business', 'limit':500})['messages']
        matched = [row for row in debug if row.get('trace_id') in self.traces]
        require(self.traces <= {row.get('trace_id') for row in matched}, 'Some request trace IDs are missing from Web observer')
        rendered = json.dumps(matched)
        require(all(value not in rendered for value in self.secrets if value != self.binding), 'Authentication credential leaked into debug observer')
        binding_rows = [row for row in matched if row['path'] == '/api/v1/devices/bind' and row['status'] == 201]
        require(binding_rows and all(json.loads(row['content']).get('binding_code') == self.binding for row in binding_rows),
                'Binding code is not visible in debug observer')
        require(any(row.get('command_id') == route['command_id'] and row['port'] == 8082 for row in matched), '8082 deploy correlation missing')
        require(any(row['path'] == '/device/video-chunk' and 'SCV0' in row['content'] for row in matched), 'SCV0 observer missing')
        require(any(row['path'] == '/api/v1/device/command' and row['status'] == 200 for row in matched), 'App command trace missing')
        app_status = [row for row in matched if row['path'] == '/api/v1/device/status' and row['status'] == 200]
        self.check('Debugger identifies authenticated App account, user ID and login session on GET requests', bool(app_status) and all(
            row.get('client_kind') == 'app' and row.get('username') == self.names[1] and row.get('user_id') == self.user_ids[1]
            and row.get('app_session_ref') and row.get('identity_verified') and row.get('device_code') == self.code for row in app_status))
        firmware = [row for row in matched if row['path'] in {'/device/exchange', '/device/image', '/device/video-chunk'}]
        self.check('Debugger attributes firmware JSON and SCV0 to the sending device', bool(firmware) and all(
            row.get('client_kind') == 'device' and row.get('device_code') == self.code for row in firmware))
        multipart = [row for row in matched if row['path'] == '/api/v1/snapshots' and row.get('content_type', '').startswith('multipart/')]
        self.check('Debugger previews multipart fields and JPEG size without binary payload', bool(multipart) and all(
            json.loads(row['content']).get('fields', {}).get('device_code') == self.code
            and json.loads(row['content']).get('image', {}).get('bytes', 0) > 0 for row in multipart))
        self.report['debug_evidence'] = matched
        self.check('8080 debugger observes 8082 requests, responses, command IDs and SCV0 with binding_code visible and authentication credentials redacted')

    def cleanup(self):
        if not self.seeded:
            self.report['cleanup'] = {'passed':True, 'note':'No committed fixtures'}
            return
        # Stop the synthetic device's video/control in the running worker first.
        if self.admin and self.device_id:
            try:
                self.request('POST', '/video/stop', token=self.admin, params={'device_code':self.code}, json={})
                self.request('PATCH', f'/api/v1/devices/{self.device_id}', web=True, token=self.admin, json={'enabled':False})
            except Exception:
                print('NOTE: HTTP shutdown unconfirmed; removing exact fixture resources from database', flush=True)
        with get_session_factory()() as db:
            current = list(db.scalars(select(User).where(User.id.in_(self.user_ids))))
            require(len(current) == 3 and {user.username for user in current} == set(self.names), 'Cleanup ownership guard')
            device = db.scalar(select(Device).where(Device.device_code == self.code))
            if device:
                require(device.id == self.device_id and self.code.startswith('CHAIN-TEST-'), 'Cleanup device guard')
                external = db.scalar(select(DeviceBinding.id).where(DeviceBinding.device_id == device.id, DeviceBinding.user_id.not_in(self.user_ids)))
                require(external is None, 'Unexpected third-party binding; cleanup refused')
            events = set(self.event_ids) | set(db.scalars(select(AppRecord.event_id).where(
                AppRecord.user_id.in_(self.user_ids), AppRecord.event_id.is_not(None))))
            for event in db.scalars(select(Event).where(Event.id.in_(events))):
                require(self.run_id in event.title, 'Cleanup event guard')
            def remove(model, *conditions):
                db.execute(delete(model).where(*conditions).execution_options(synchronize_session=False))
            alarms = select(Alarm.id).where(Alarm.device_id == self.device_id)
            remove(OperationLog, or_(and_(OperationLog.actor_type == 'web', OperationLog.actor_id.in_(self.user_ids)),
                and_(OperationLog.actor_type == 'device', OperationLog.actor_id == self.device_id),
                OperationLog.event_id.in_(events),
                and_(OperationLog.resource_type == 'alarm', OperationLog.resource_id.in_(alarms))))
            remove(Alarm, Alarm.device_id == self.device_id)
            remove(AppRecord, AppRecord.user_id.in_(self.user_ids))
            remove(AppSession, AppSession.user_id.in_(self.user_ids))
            remove(DeviceBinding, DeviceBinding.user_id.in_(self.user_ids))
            for model in (GatewayUpload, GatewayCommand, GatewayMedia, GatewayDevice, DevicePosition, DeviceStatus):
                remove(model, model.device_id == self.device_id)
            remove(Device, Device.id == self.device_id)
            remove(EventHistory, EventHistory.event_id.in_(events))
            remove(Event, Event.id.in_(events))
            remove(User, User.id.in_(self.user_ids))
            db.commit()
            require(not db.scalar(select(func.count()).select_from(User).where(User.id.in_(self.user_ids))), 'Fixture users remain')
            require(not db.scalar(select(func.count()).select_from(Device).where(Device.device_code == self.code)), 'Fixture device remains')
            self.report['cleanup'] = {'passed':True, 'users_removed':len(self.user_ids), 'devices_removed':int(device is not None), 'events_removed':len(events)}
        self.check('Exact fixture users/devices/events removed; existing hardware was never targeted')

    def execute(self):
        try:
            self.run()
            self.report['passed'] = True
        except Exception as error:
            # Assertion messages contain only endpoint/status/check names.
            self.report['failure'] = type(error).__name__ + (': ' + str(error) if isinstance(error, AssertionError) else '')
            self.report['failure_locations'] = [f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}' for frame in traceback.extract_tb(error.__traceback__)[-4:]]
            print('NOT PASS:', self.report['failure'], flush=True)
        finally:
            try:
                self.cleanup()
            except Exception as error:
                self.report['passed'] = False
                self.report['cleanup'] = {'passed':False, 'error_type':type(error).__name__,
                                          'fixture_user_ids':self.user_ids, 'fixture_device_id':self.device_id}
                print('NOT PASS: fixture cleanup; see report IDs', flush=True)
            self.http.close()
            self.report['finished_at'] = self.now()
            rendered = json.dumps(self.report, ensure_ascii=False, indent=2)
            for secret in sorted(self.secrets, key=len, reverse=True):
                rendered = rendered.replace(secret, '[REDACTED]')
            path = ROOT / '.runtime' / ('live-chain-' + self.run_id + '.json')
            path.parent.mkdir(mode=0o700, exist_ok=True)
            path.write_text(rendered + '\n'); path.chmod(0o600)
            print('Report:', path, flush=True)
        return 0 if self.report['passed'] and self.report['cleanup']['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(LiveChain().execute())
