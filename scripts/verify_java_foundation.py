"""Java HTTP/PostGIS foundation regression in a disposable schema.

The configured local database is only used to create a uniquely named schema.
Existing accounts, hardware, public tables and services are never modified.
"""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def free_udp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def main():
    from sqlalchemy import create_engine, text
    from app.core.config import get_database_url
    from app.core.security import hash_password
    import jwt
    url = get_database_url()
    if (url.host, url.port, url.database, url.username) != ('127.0.0.1', 5433, 'risk_incident', 'risk_user'):
        raise SystemExit('BLOCKED: this verification only permits the project native local database.')
    engine = create_engine(url, hide_parameters=True)
    schema = 'risk_java_verify_' + secrets.token_hex(8)
    assert schema.isidentifier()
    created = False
    process = None
    checks = 0
    password = secrets.token_urlsafe(20)
    key = secrets.token_urlsafe(48)
    headers = {}
    management, business = free_port(), free_port()
    while management == business:
        business = free_port()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(port, path, method='GET', body=None, token=None, *, raw_body=None, content_type=None):
        packet = raw_body if raw_body is not None else None if body is None else json.dumps(body, ensure_ascii=False).encode()
        request_headers = {'Content-Type': content_type or 'application/json'}
        if token:
            request_headers['Authorization'] = 'Bearer ' + token
        req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=packet, method=method, headers=request_headers)
        try:
            response = opener.open(req, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            raw = response.read()
            return response.status, (raw if response.headers.get('Content-Type', '').startswith('image/') else json.loads(raw)) if raw else None

    def check(condition, label):
        nonlocal checks
        if not condition:
            raise AssertionError(label)
        checks += 1
        if os.environ.get('RISK_VERIFY_VERBOSE') == 'true':
            print(f'PASS {checks}: {label}', flush=True)

    environment = {**os.environ, 'DATABASE_URL': url.render_as_string(hide_password=False), 'RISK_UDP_ENABLED': 'true',
        'VIDEO_UDP_HOST': '127.0.0.1', 'VIDEO_UDP_PORT': str(free_udp_port()), 'ALARM_SWEEP_ENABLED': 'false',
        'SECRET_KEY': key, 'BINDING_CODE_KEY': key, 'RISK_DATABASE_SCHEMA': schema,
        'RISK_MANAGEMENT_HOST': '127.0.0.1', 'RISK_BUSINESS_HOST': '127.0.0.1',
        'RISK_MANAGEMENT_PORT': str(management), 'RISK_BUSINESS_PORT': str(business)}
    java = [str(ROOT / '.tools/jdk-21/bin/java'), '-Drisk.project-root=' + str(ROOT),
            '-jar', str(ROOT / 'backend-java/target/risk-platform-backend-1.0.0.jar')]

    def schema_command(command, expected=0, body=None):
        result = subprocess.run([*java, command], cwd=ROOT, env=environment, input=b'' if body is None else json.dumps(body).encode(),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=75)
        if result.returncode != expected:
            print(result.stdout.decode('utf-8', errors='replace')[-3000:])
        check(result.returncode == expected, f'Java schema command {command}, expected exit {expected}')

    with tempfile.NamedTemporaryFile(prefix='risk-java-postgis-', suffix='.log') as log:
        try:
            with engine.begin() as connection:
                connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            created = True
            schema_command('--migrate')
            schema_command('--database-check')
            schema_command('--migrate')
            with engine.begin() as connection:
                connection.execute(text(f'SET search_path TO "{schema}",public'))
                check(connection.scalar(text('SELECT count(*) FROM risk_schema_history')) == 12, 'fresh Java migrations preserve all 12 legacy revisions')
                checksum = connection.scalar(text("SELECT checksum FROM risk_schema_history WHERE version='0012_binding_secret'"))
                connection.execute(text("UPDATE risk_schema_history SET checksum=repeat('0',64) WHERE version='0012_binding_secret'"))
            schema_command('--database-check', expected=1)
            schema_command('--migrate', expected=1)
            with engine.begin() as connection:
                connection.execute(text(f'SET search_path TO "{schema}",public'))
                connection.execute(text("UPDATE risk_schema_history SET checksum=:checksum WHERE version='0012_binding_secret'"), dict(checksum=checksum))
                connection.execute(text('ALTER TABLE devices DROP COLUMN binding_code_ciphertext'))
                connection.execute(text("DELETE FROM risk_schema_history WHERE version='0012_binding_secret'"))
                connection.execute(text("UPDATE alembic_version SET version_num='0011_cooperation'"))
            schema_command('--migrate')
            schema_command('--database-check')
            with engine.begin() as connection:
                connection.execute(text(f'DROP TABLE "{schema}".risk_schema_history'))
            schema_command('--migrate')
            with engine.connect() as connection:
                check(connection.scalar(text(f"SELECT count(*) FROM \"{schema}\".risk_schema_history WHERE origin='legacy'")) == 12, 'existing Alembic head is adopted without recreating tables')
            initialization = dict(username='admin-fixture', password=password, confirm_password=password)
            schema_command('--init-admin', body=initialization)
            schema_command('--init-admin', expected=1, body=initialization)
            with engine.begin() as connection:
                connection.execute(text(f'SET search_path TO "{schema}",public'))
                user_ids = {}
                for name, role, purpose in [('admin-fixture', 'admin', 'web'), ('app-fixture', 'viewer', 'app'), ('other-fixture', 'viewer', 'app')]:
                    if name == 'admin-fixture':
                        user_ids[name] = connection.scalar(text('SELECT id FROM users WHERE username=:name'), dict(name=name))
                        continue
                    user_ids[name] = connection.scalar(text('INSERT INTO users(username,password_hash,role,account_type,enabled) VALUES (:name,:hash,:role,:purpose,true) RETURNING id'),
                        dict(name=name, hash=hash_password(password), role=role, purpose=purpose))
                master = connection.scalar(text("INSERT INTO devices(device_code,name,device_type,enabled) VALUES ('JAVA-M-001','Java isolated fixture','master_cone',true) RETURNING id"))
                slave = connection.scalar(text("INSERT INTO devices(device_code,name,device_type,enabled) VALUES ('JAVA-S-001','Java isolated slave','slave_cone',true) RETURNING id"))
                connection.execute(text('INSERT INTO device_status(device_id) VALUES (:id)'), dict(id=master))
                connection.execute(text("INSERT INTO device_bindings(user_id,device_id,binding_status) VALUES (:user,:device,'active')"), dict(user=user_ids['app-fixture'], device=master))
            process = subprocess.Popen(java, cwd=ROOT, env=environment,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError('Java process exited during startup')
                try:
                    if request(management, '/ready')[0] == 200 and request(business, '/ready')[0] == 200:
                        break
                except OSError:
                    pass
                time.sleep(.2)
            else:
                raise RuntimeError('Java startup timeout')
            check(request(management, '/api/v1/users')[0] == 401, 'management authentication gate')
            status, setup = request(management, '/api/v1/auth/setup')
            check(status == 200 and not setup['initialization_required'], 'existing accounts disable setup')
            status, web = request(management, '/api/v1/auth/login', 'POST', dict(username='admin-fixture', password=password))
            check(status == 200 and isinstance(web['user']['id'], int), 'legacy Python scrypt Web login')
            web_token = web['access_token']
            decoded = jwt.decode(web_token, key, algorithms=['HS256'], issuer='risk-incident-platform', audience='risk-platform:web')
            check(decoded['client_type'] == 'web', 'Python accepts Java JWT')
            status, app = request(business, '/api/v1/auth/login', 'POST', dict(username='app-fixture', password=password, client='android', appVersion='1.0.0'))
            check(status == 200 and app['token'] == app['access_token'] and app['user']['id'].startswith('u-'), 'App login contract is distinct')
            token = app['token']
            check(request(management, '/api/v1/auth/login', 'POST', dict(username='app-fixture', password=password))[0] == 403, 'App account cannot use Web login')
            check(request(business, '/api/v1/auth/login', 'POST', dict(username='admin-fixture', password=password))[0] == 403, 'Web account cannot use App login')
            check(request(management, '/api/v1/users', token=token)[0] == 403, 'App token cannot read global users')
            check(request(management, '/api/v1/devices', token=web_token)[1][0]['device_code'] == 'JAVA-M-001', 'device read contract')
            status, created_user = request(management, '/api/v1/users', 'POST', dict(username='created-app', password=password, confirm_password=password, role='viewer', account_type='app'), web_token)
            check(status == 201 and created_user['account_type'] == 'app' and 'password_hash' not in created_user, 'safe account creation')
            event_body = dict(event_type='traffic_accident', latitude=30.5, longitude=104.1, road_name='测试道路_%', lane=2)
            status, event = request(management, '/api/v1/events', 'POST', event_body, web_token)
            check(status == 201 and event['event_status'] == 'pending' and event['location']['coordinates'] == [104.1, 30.5], 'PostGIS event creation')
            event_id = event['id']
            search_status, matches = request(management, '/api/v1/events?' + urlencode({'q': '_%'}), token=web_token)
            check(search_status == 200 and matches[0]['id'] == event_id, 'literal wildcard search')
            check(request(management, f'/api/v1/events/{event_id}', 'PATCH', {'lane': None}, web_token)[1]['lane'] is None, 'explicit null patch')
            check(request(management, f'/api/v1/events/{event_id}/activate', 'POST', {}, web_token)[1]['event_status'] == 'active', 'event transition')
            check(request(management, f'/api/v1/events/{event_id}/close', 'POST', {}, web_token)[0] == 409, 'illegal transition rejected')
            sampled = (datetime.now(timezone.utc) - timedelta(seconds=1)).replace(microsecond=123456).isoformat()
            sample = dict(sample_id='java-real-position-1', device_code='JAVA-M-001', device_type='master_cone', coordinate_system='WGS84',
                          latitude=30.5, longitude=104.1, recorded_at=sampled.replace('.123456+', '.123456100+'), position_accuracy=1.5)
            status, position = request(business, '/api/v1/device/position', 'POST', sample, token)
            check(status == 201 and position['current_position_updated'] and position['source'] == 'app_relay', 'position relay storage')
            check(datetime.fromisoformat(position['position']['recorded_at']) == datetime.fromisoformat(sampled), 'position timestamps retain Python microsecond precision')
            check(position['current_status']['last_heartbeat_at'] is None and position['current_status']['online_status'] == 'unknown', 'position relay does not renew device heartbeat')
            status, app_devices = request(business, '/api/v1/devices', token=token)
            check(status == 200 and app_devices['devices'][0]['device_code'] == 'JAVA-M-001', 'App device aliases remain scoped to binding')
            status, app_status = request(business, '/api/v1/device/status?device_code=JAVA-M-001', token=token)
            check(status == 200 and app_status['position']['latitude'] == 30.5 and app_status['gps']['lat'] == 30.5, 'App state exposes fresh relayed GNSS without fabricating heartbeat')
            check(request(business, '/api/v1/device/status?device_code=JAVA-S-001', token=token)[0] == 403, 'App cannot use an unbound gateway')
            repeated_status, repeated = request(business, '/api/v1/device/position', 'POST', sample, token)
            check(repeated_status == 200 and repeated['duplicate'] and repeated['position']['id'] == position['position']['id'], 'position idempotency')
            precise_status, precise_repeat = request(business, '/api/v1/device/position', 'POST', {**sample, 'recorded_at': sampled}, token)
            check(precise_status == 200 and precise_repeat['duplicate'], 'microsecond and nanosecond forms share the legacy idempotency fingerprint')
            equal_status, equal_sample = request(business, '/api/v1/device/position', 'POST', {**sample, 'sample_id': 'same-microsecond', 'latitude': 30.6, 'recorded_at': sampled.replace('.123456+', '.123456999+')}, token)
            check(equal_status == 201 and not equal_sample['current_position_updated'] and equal_sample['current_status']['current_position']['coordinates'][1] == 30.5, 'submicrosecond differences never overwrite current coordinates')
            check(request(business, '/api/v1/device/position', 'POST', {**sample, 'latitude': 30.6}, token)[0] == 409, 'sample conflict')
            check(request(business, '/api/v1/device/position', 'POST', {**sample, 'sample_id': 'future', 'recorded_at': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}, token)[0] == 422, 'future position rejection')
            status, refreshed = request(business, '/api/v1/auth/refresh', 'POST', {'refreshToken': app['refreshToken']})
            check(status == 200 and refreshed['refreshToken'] != app['refreshToken'], 'refresh token rotation')
            check(request(business, '/api/v1/auth/refresh', 'POST', {'refreshToken': app['refreshToken']})[0] == 401, 'old refresh revoked')
            check(request(business, '/api/v1/auth/logout', 'POST', {}, refreshed['token'])[0] == 204, 'logout')
            check(request(business, '/api/v1/auth/profile', token=token)[0] == 401, 'logout revokes existing access session')
            with engine.connect() as connection:
                count = connection.scalar(text(f'SELECT count(*) FROM "{schema}".device_positions'))
                check(count == 2, 'rejected and repeated positions leave no extra history')
            fresh_app = request(business, '/api/v1/auth/login', 'POST', dict(username='app-fixture', password=password))[1]['token']
            run_gateway_checks(request, check, engine, schema, master, management, business, web_token, fresh_app)
            run_management_checks(request, check, management, web_token, password, event_id)
            run_cone_checks(request, check, engine, schema, management, web_token, master, slave, event_id)
            other_app = request(business, '/api/v1/auth/login', 'POST', dict(username='other-fixture', password=password))[1]['token']
            run_record_checks(request, check, management, business, web_token, fresh_app, other_app)
            run_diagnostics_checks(request, check, management, business, web_token, fresh_app)
            run_socket_checks(request, check, management, business, web_token, fresh_app, other_app)
            with engine.begin() as connection:
                connection.execute(text(f"UPDATE \"{schema}\".device_status SET last_heartbeat_at=clock_timestamp()-interval '3 minutes' WHERE device_id=:id"), dict(id=master))
                before = connection.scalar(text(f'SELECT count(*) FROM "{schema}".gateway_commands'))
            schema_command('--alarm-sweep')
            with engine.connect() as connection:
                check(connection.scalar(text(f'SELECT online_status FROM "{schema}".device_status WHERE device_id=:id'), dict(id=master)) == 'offline', 'Java alarm worker detects expired physical heartbeat')
                check(connection.scalar(text(f"SELECT count(*) FROM \"{schema}\".alarms WHERE device_id=:id AND alarm_type='master_cone_offline' AND status='open'"), dict(id=master)) > 0, 'Java alarm worker persists evidence-driven offline alarm')
                check(connection.scalar(text(f'SELECT count(*) FROM "{schema}".gateway_commands')) == before, 'alarm scans never create motor commands')
            print(f'PASS: {checks} Java HTTP/PostGIS foundation checks; isolated schema; existing accounts, devices and tables untouched.')
        finally:
            if process is not None:
                if sys.exc_info()[0] is not None and os.environ.get('RISK_VERIFY_THREAD_DUMP') == 'true':
                    try:
                        subprocess.run([str(ROOT / '.tools/jdk-21/bin/jcmd'), str(process.pid), 'Thread.dump_to_file', '-format=json', '/tmp/risk-java-verify-threads.json'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                process.terminate()
                try:
                    process.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait(timeout=5)
            if created:
                with engine.begin() as connection:
                    connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            engine.dispose()


def run_gateway_checks(request, check, engine, schema, master, management, business, token, app_token):
    """Only fixture hardware is simulated; no request reaches a real device."""
    from sqlalchemy import text
    client = secrets.token_hex(16)
    boot, nonce = secrets.token_hex(8), secrets.token_hex(8)
    seq = 0
    operator_sequence = 0
    raw = dict(uptime_ms=100, armed=False, moving=False, action='stopped', e1=0, e2=0,
               deployment_state='idle', deployment_id='', task_revision=0, battery=90,
               deployment_capable=True, cooperation_capable=True, event_replay_capable=True,
               hold_capable=True, lamp_capable=True, camera_online=True, video_capable=True,
               slaves=[dict(device_code='JAVA-S-001', device_type='slave_cone', online=True,
                            boot_id='0123abcd', armed=False, moving=False, task_state='idle')])
    def exchange(**extra):
        nonlocal seq
        seq += 1
        packet = dict(device_code='JAVA-M-001', device_type='master_cone', boot_id=boot,
                      nonce=nonce, request_seq=seq, status=raw, events=[], event_base=0)
        packet.update(extra)
        return request(business, '/device/exchange', 'POST', packet)
    def command(action, **extra):
        nonlocal operator_sequence
        operator_sequence += 1
        return request(management, '/command?device_code=JAVA-M-001', 'POST',
                       dict(action=action, client_id=client, request_seq=operator_sequence, **extra), token)
    def event(row, event_seq, status='completed'):
        return dict(command_id=row['command_id'], action=row['action'], status=status, reason='',
                    event_seq=event_seq, target_device_code='JAVA-M-001', task_revision=row.get('task_revision', 0))
    status, first = exchange()
    check(status == 200 and first['command'] is None, 'firmware first handshake')
    check(command('arm')[0] == 400, 'commands wait for second exchange')
    check(exchange()[0] == 200, 'firmware second exchange')
    check(request(business, '/device/exchange', 'POST', dict(device_code='JAVA-M-001', device_type='master_cone',
          boot_id=boot, nonce=nonce, request_seq=seq, status=raw))[0] == 400, 'firmware replay rejected')
    check(request(business, '/status?device_code=JAVA-M-001', token=token)[0] == 200, 'shared state on both HTTP listeners')
    status, arm = command('arm')
    check(status == 202, 'arm queued')
    status, response = exchange()
    arm_wire = response['command']
    check(status == 200 and arm_wire['command_id'] == arm['command_id'], 'queued command delivered')
    raw['armed'] = True
    status, response = exchange(events=[event(arm_wire, 1)])
    check(status == 200 and response['event_ack'] == 1, 'replayed receipt committed with ACK')
    status, route = command('deploy', steps=[dict(action='forward', value=5)])
    check(status == 202, 'route queued')
    status, response = exchange()
    wire = response['command']
    check(status == 200 and wire['command_id'] == route['command_id'] and wire['task_revision'] == 1, 'server allocates route revision')
    raw.update(armed=False, deployment_id=wire['command_id'], deployment_state='deployed', task_revision=wire['task_revision'])
    check(exchange(events=[event(wire, 2)])[1]['event_ack'] == 2, 'route terminal replay event')
    status, snapshot = command('snapshot')
    check(status == 202, 'snapshot queued')
    jpeg = bytes.fromhex('ffd8ffe00002ffd9')
    import base64
    seq += 1
    chunk = dict(device_code='JAVA-M-001', device_type='master_cone', boot_id=boot, nonce=nonce, request_seq=seq,
                 image_id=snapshot['command_id'], kind='snapshot', total_bytes=len(jpeg), chunk_count=1, chunk_index=0,
                 chunk_size=1024, sha256=hashlib.sha256(jpeg).hexdigest(), data=base64.b64encode(jpeg).decode(), metadata={})
    status, uploaded = request(business, '/device/image', 'POST', chunk)
    check(status == 200 and uploaded['complete'], 'JPEG checksum and persistence')
    check(request(business, f"/snapshot/{snapshot['command_id']}.jpg")[0] == 401, 'snapshot requires Bearer authentication')
    check(request(management, f"/snapshot/{snapshot['command_id']}.jpg", token=token)[1] == jpeg, 'validated JPEG can be fetched by authorized administrator')
    seq += 1
    check(request(business, '/device/image', 'POST', {**chunk, 'request_seq': seq})[1]['complete'], 'JPEG duplicate chunk idempotency')
    status, plan = request(management, '/cooperation/start?device_code=JAVA-M-001', 'POST',
                           dict(nodes=[dict(target_device_code='JAVA-M-001', steps=[dict(action='forward', value=5)])]), token)
    check(status == 200 and plan['state'] == 'arming', 'sequential lifecycle starts with arm')
    arm_wire = exchange()[1]['command']
    raw['armed'] = True
    status, response = exchange(events=[event(arm_wire, 3)])
    route_wire = response['command']
    check(status == 200 and route_wire['action'] == 'deploy', 'arm receipt and actual state release route')
    raw.update(armed=False, deployment_id=route_wire['command_id'], deployment_state='deployed', task_revision=route_wire['task_revision'])
    check(exchange(events=[event(route_wire, 4)])[0] == 200, 'arrival receipt accepted')
    current = request(management, '/status?device_code=JAVA-M-001', token=token)[1]['cooperation']
    check(current['state'] == 'awaiting_deployment_verification', 'arrival still requires human verification')
    status, verified = request(management, '/cooperation/control?device_code=JAVA-M-001', 'POST', dict(action='verify', confirmed=True), token)
    check(status == 200 and verified['state'] == 'deployment_verified', 'human verification closes sequential plan')
    status, plan = request(management, '/cooperation/start?device_code=JAVA-M-001', 'POST',
                           dict(nodes=[dict(target_device_code='JAVA-M-001', steps=[dict(action='forward', value=5)])]), token)
    check(status == 200, 'next plan can reserve released device')
    with engine.begin() as connection:
        connection.execute(text(f'UPDATE "{schema}".gateway_devices SET last_seen_at=now()-interval \'30 seconds\' WHERE device_id=:id'), dict(id=master))
    status, stopped = command('stop')
    check(status == 202 and stopped['task_cancelled'] and stopped['status'] == 'cancelled' and stopped['stop_request']['status'] == 'unavailable', 'offline cancel releases reservation without claiming physical stop')
    # Late completion cannot resurrect the cloud reservation after cancellation.
    check(exchange(events=[event(route_wire, 5)])[0] == 200, 'obsolete replay consumed after cancellation')
    current = request(management, '/status?device_code=JAVA-M-001', token=token)[1]['cooperation']
    check(current['state'] == 'aborted', 'terminal plan never revived by late receipt')
    previous_boot = boot
    boot = secrets.token_hex(8)
    seq = 0
    check(exchange()[0] == 200, 'new device boot establishes a new epoch')
    check(request(business, '/device/exchange', 'POST', dict(device_code='JAVA-M-001', device_type='master_cone',
          boot_id=previous_boot, nonce=nonce, request_seq=100, status=raw))[0] == 400, 'retired boot cannot regain control')
    raw.update(deployment_id='', deployment_state='idle', task_revision=0, armed=False,
               distance_cooperation_capable=True, manual_intervention_capable=True)
    raw['slaves'][0].update(intervention_capable=True, task_id='', task_revision=0, task_state='idle')
    check(exchange()[0] == 200, 'distance-capable handshake')
    status, plan = request(management, '/cooperation/start?device_code=JAVA-M-001', 'POST',
        dict(execution_mode='distance', launch_distance_cm=2,
             nodes=[dict(target_device_code='JAVA-M-001', steps=[dict(action='forward', value=5)]),
                    dict(target_device_code='JAVA-S-001', steps=[dict(action='forward', value=5)])]), token)
    check(status == 200 and plan['state'] == 'arming', 'distance parent and embedded child created')
    status, response = exchange()
    parent = response['command']
    check(status == 200 and parent['action'] == 'distance_deploy' and parent['slave_task_id'] != parent['command_id'], 'only parent distance command reaches firmware')
    child = dict(command_id=parent['slave_task_id'], action='deploy', task_revision=parent['slave_task_revision'])
    raw.update(deployment_id=parent['command_id'], task_revision=parent['task_revision'], deployment_state='deploying', armed=True, moving=True)
    raw['slaves'][0].update(task_id=child['command_id'], task_revision=child['task_revision'], task_state='deploying', armed=True)
    raw['distance_cooperation'] = dict(command_id=parent['command_id'], slave_task_id=child['command_id'], state='leader_running', pause_ready=False)
    check(exchange(events=[event(parent, 1, 'accepted')])[0] == 200, 'distance parent accepted')
    status, paused = request(management, '/cooperation/control?device_code=JAVA-M-001', 'POST', dict(action='pause'), token)
    check(status == 200 and paused['state'] == 'pause_pending', 'group pause waits for field confirmation')
    pause_wire = exchange()[1]['command']
    raw.update(moving=False)
    raw['distance_cooperation'].update(state='paused', pause_ready=True)
    check(exchange(events=[event(pause_wire, 2)])[0] == 200, 'group parked pause receipt')
    state = request(management, '/status?device_code=JAVA-M-001', token=token)[1]['cooperation']
    check(state['state'] == 'paused', 'paused established by device report and receipt')
    status, jog = command('jog', task_id=parent['command_id'], target_device_code='JAVA-S-001', direction='left', duration_ms=200)
    check(status == 202, 'bounded slave jog allowed only while group paused')
    jog_wire = exchange()[1]['command']
    check(jog_wire['task_revision'] == parent['task_revision'] and jog_wire['target_boot_id'] == '0123abcd', 'slave intervention carries parent revision and slave boot')
    jog_event = {**event(jog_wire, 3), 'target_device_code': 'JAVA-S-001'}
    check(exchange(events=[jog_event])[0] == 200, 'jog completion receipt')
    raw['distance_cooperation']['manual_used'] = True
    check(exchange()[0] == 200, 'manual field observation')
    check(request(management, '/cooperation/control?device_code=JAVA-M-001', 'POST', dict(action='resume'), token)[0] == 409, 'resume requires explicit position confirmation after manual jog')
    status, resumed = request(management, '/cooperation/control?device_code=JAVA-M-001', 'POST', dict(action='resume', position_confirmed=True), token)
    check(status == 200 and resumed['state'] == 'resume_pending', 'confirmed group resume queued')
    resume_wire = exchange()[1]['command']
    raw['distance_cooperation'].update(state='both_running', pause_ready=False)
    check(exchange(events=[event(resume_wire, 4)])[0] == 200, 'matching resume acknowledgment')
    raw.update(deployment_state='deployed', armed=False, moving=False)
    raw['slaves'][0].update(task_state='deployed', armed=False, moving=False)
    raw['distance_cooperation'].update(state='completed')
    master_route = {**event(parent, 5), 'action': 'deploy'}
    child_route = {**event(child, 6), 'target_device_code': 'JAVA-S-001'}
    check(exchange(events=[master_route, child_route])[0] == 200, 'both versioned routes physically arrived')
    check(exchange(events=[event(parent, 7)])[0] == 200, 'parent confirms both complete')
    state = request(management, '/status?device_code=JAVA-M-001', token=token)[1]['cooperation']
    check(state['state'] == 'awaiting_deployment_verification', 'distance completion still needs human verification')
    check(request(management, '/cooperation/control?device_code=JAVA-M-001', 'POST', dict(action='verify', confirmed=True), token)[1]['state'] == 'deployment_verified', 'distance plan human verification')
    run_udp_checks(request, check, engine, schema, management, business, token, app_token, boot)
    check(exchange()[0] == 200, 'HTTP authority resumes after UDP preview verification')
    for code, secret in [('JAVA-M-001', '123456'), ('JAVA-S-001', '456789')]:
        check(request(management, f'/api/v1/gateway/devices/{code}/binding-code', 'PUT', dict(binding_code=secret), token)[0] == 200, 'explicit pairing code configuration for App deployment')
    body = dict(clientRequestId='java-app-deployment', name='Java App route', lane=1, L=.05, d=.02,
                master=dict(device_code='JAVA-M-001', device_type='master_cone', binding_code='123456'),
                slaves=[dict(device_code='JAVA-S-001', device_type='slave_cone', binding_code='456789', order=1)])
    status, app_plan = request(business, '/api/v1/deployments', 'POST', body, app_token)
    check(status == 201 and app_plan['state'] == 'ready' and app_plan['executionMode'] == 'distance', 'App deployment compiles full routes without starting motion')
    identity = app_plan['deploymentId']
    check(request(business, '/api/v1/deployments', 'POST', body, app_token)[1]['deploymentId'] == identity, 'App plan request idempotency')
    check(request(business, '/api/v1/deployments', 'POST', {**body, 'name': 'changed'}, app_token)[0] == 409, 'App plan conflicting request rejected')
    start = dict(commandId='java-app-start', confirmed=True, precheck=dict(startLineConfirmed=True, orderConfirmed=True, safetyConfirmed=True))
    check(request(business, f'/api/v1/deployments/{identity}/start', 'POST', dict(commandId='bad'), app_token)[0] == 400, 'App deployment cannot start without field prechecks')
    status, started = request(business, f'/api/v1/deployments/{identity}/start', 'POST', start, app_token)
    check(status == 202 and started['state'] == 'starting', 'App deployment start queues parent after confirmed prechecks')
    check(request(business, f'/api/v1/deployments/{identity}/start', 'POST', start, app_token)[1]['commandId'] == started['commandId'], 'App action retry returns the same command')
    parent = exchange()[1]['command']
    before = request(business, f'/api/v1/deployments/{identity}', token=app_token)[1]['revision']
    exchange()
    after = request(business, f'/api/v1/deployments/{identity}', token=app_token)[1]['revision']
    check(before == after, 'unchanged device polls do not invalidate human verification revision')
    raw.update(deployment_id=parent['command_id'], task_revision=parent['task_revision'], deployment_state='deploying', armed=True, moving=True)
    raw['slaves'][0].update(task_id=parent['slave_task_id'], task_revision=parent['slave_task_revision'], task_state='deploying', armed=True, moving=False)
    raw['distance_cooperation'] = dict(command_id=parent['command_id'], slave_task_id=parent['slave_task_id'], state='leader_running', pause_ready=False)
    check(exchange(events=[event(parent, 8, 'accepted')])[0] == 200, 'App parent observed running')
    check(request(business, f'/api/v1/deployments/{identity}/pause', 'POST', {}, app_token)[0] == 202, 'App group pause')
    pause_wire = exchange()[1]['command']
    raw.update(moving=False)
    raw['distance_cooperation'].update(state='paused', pause_ready=True)
    check(exchange(events=[event(pause_wire, 9)])[0] == 200, 'App pause physically confirmed')
    manual = dict(commandId='java-manual', sessionId='java-session', seq=1, device_code='JAVA-S-001', device_type='slave_cone', dir='left')
    status, moving = request(business, f'/api/v1/deployments/{identity}/manual/move', 'POST', manual, app_token)
    check(status == 202 and moving['manualActive'] and not moving['poseAvailable'], 'App manual grants bounded permission without inventing pose')
    check(request(business, f'/api/v1/deployments/{identity}/manual/move', 'POST', manual, app_token)[1]['ignored'], 'duplicate manual sequence cannot issue another pulse')
    time.sleep(1.1)
    expired = request(business, f'/api/v1/deployments/{identity}/manual/move', 'POST', {**manual, 'seq': 2}, app_token)[1]
    check(expired['ignored'] and not expired['manualActive'], 'watchdog closes expired 800ms session; late renewal cannot restart it')
    status, aborted = request(business, f'/api/v1/deployments/{identity}/abort', 'POST', dict(commandId='java-app-abort'), app_token)
    check(status == 202 and aborted['state'] == 'aborted', 'App abort cancels parent and releases reservation')
    boot = secrets.token_hex(8)
    raw.clear()
    raw.update(uptime_ms=100, armed=False, moving=False, action='stopped', e1=0, e2=0,
               deployment_state='idle', deployment_id='', task_revision=0, battery=90,
               deployment_capable=True, event_replay_capable=True, hold_capable=True,
               lamp_capable=True, camera_online=True, video_capable=True, slaves=[])
    exchange(); exchange()
    def app_command(action_type, **values):
        return request(business, '/api/v1/device/command', 'POST', dict(device_code='JAVA-M-001', type=action_type, **values), app_token)
    if request(business, '/api/v1/device/status?device_code=JAVA-M-001', token=app_token)[1]['estopLocked']:
        check(app_command('resume')[1]['accepted'], 'fixture clears a previous confirmed safety fence through the normal App protocol')
        unlock = exchange()[1]['command']
        raw['armed'] = True
        ack = request(management, '/status?device_code=JAVA-M-001', token=token)[1]['event_ack']
        exchange(events=[event(unlock, ack + 1)])
        raw['armed'] = False
        exchange()
    move = app_command('move', dir='forward')[1]
    check(move['accepted'], 'App movement first queues arm while disarmed')
    replacement = app_command('move', dir='left')[1]
    check(replacement['accepted'] and replacement['commandId'] == move['commandId'], 'App coalesces unsent motion without creating duplicate arms')
    wire = exchange()[1]['command']
    check(wire['action'] == 'arm', 'physical firmware receives arm before App movement')
    raw['armed'] = True
    ack = request(management, '/status?device_code=JAVA-M-001', token=token)[1]['event_ack']
    motion = exchange(events=[event(wire, ack + 1)])[1]['command']
    check(motion['action'] == 'left', 'only latest queued motion follows actual arm receipt')
    check(app_command('stop')[1]['accepted'], 'App stop cancels ordinary motion')
    check(app_command('task_start', kind='fixed_distance', targetM=.03, lane=1)[1]['accepted'], 'App metre-based route is compiled to firmware commands')
    task = request(business, '/api/v1/device/status?device_code=JAVA-M-001', token=app_token)[1]['task']
    check(task['targetM'] == .03 and task['state'] == 'running', 'App route projection retains requested metres')
    check(app_command('task_start', kind='fixed_distance', targetM=.04, lane=1)[1]['reason'] == 'task_running', 'App prevents overlapping tasks')
    check(app_command('task_cancel')[1]['accepted'], 'App can cancel an unfinished task before delivery')
    with engine.connect() as connection:
        check(connection.scalar(text(f'SELECT status FROM "{schema}".gateway_commands WHERE id=:id'), dict(id=task['commandId'])) == 'cancelled', 'App cancellation persists terminal command state')
    check(app_command('segment_confirm', taskId='old-task')[1]['accepted'] is False, 'App cannot resume cancelled segment work')
    excessive = app_command('task_start', kind='fixed_distance', targetM=20, segments=[dict(action='fwd', value=20)], mode='auto', lane=1)[1]
    check(excessive.get('reason') == 'route_exceeds_firmware_budget' and '240.4' in excessive.get('message', ''), 'App budget rejection retains computed duration and legacy error reason')
    check(app_command('estop')[1]['accepted'], 'App emergency stop latches the server fence')
    check(app_command('move', dir='forward')[1]['reason'] == 'estop_locked', 'App emergency fence rejects later motion')
    check(request(business, '/api/v1/device/command', 'POST', dict(device_code='JAVA-S-001', type='stop'), app_token)[0] == 403, 'App cannot command an unbound independent device')


def run_management_checks(request, check, port, token, password, event_id):
    status, device = request(port, '/api/v1/devices/register', 'POST',
                             dict(device_code='EIE-901', name='Java triangle fixture', device_type='triangle'), token)
    check(status == 201 and 'device_token_hash' not in device, 'device registration hides credentials')
    device_id = device['id']
    status, issued = request(port, f'/api/v1/devices/{device_id}/token', 'POST', {}, token)
    check(status == 200 and issued['device_token'].startswith('rip_device_'), 'independent hardware credential')
    hardware_token = issued['device_token']
    status, hardware = request(port, '/api/v1/device-ingest/EIE-901/status', 'POST', dict(work_status='idle', battery=90), hardware_token)
    check(status == 200 and hardware['online_status'] == 'online', 'authenticated device heartbeat')
    check(request(port, '/api/v1/device-ingest/EIE-901/status', 'POST', dict(battery=None), hardware_token)[0] == 422, 'null status rejected with legacy Web validation status')
    status, identified = request(port, '/api/v1/device-ingest/EIE-901/identify', 'POST',
                                 dict(device_code='EIE-901', device_type='triangle', binding_code='123456'), hardware_token)
    check(status == 200 and identified['binding_code_registered'], 'hardware identity and encrypted pairing code')
    status, bound = request(port, '/api/v1/device-bindings/bind', 'POST',
                            dict(username='created-app', password=password, device_code='EIE-901', binding_code='123456'))
    check(status == 201 and bound['binding_status'] == 'active', 'legacy binding creates scoped App token')
    app_token = bound['access_token']
    check(request(port, '/api/v1/my-device', token=app_token)[1]['device_code'] == 'EIE-901', 'bound user device projection')
    check(request(port, '/api/v1/users', token=app_token)[0] == 403, 'binding cannot grant global permissions')
    status, task = request(port, '/api/v1/triangle-tasks', 'POST',
                           dict(task_code='JAVA-TRIANGLE-1', device_id=device_id, event_id=event_id,
                                road_scene='测试', traffic_direction='北向', target_distance_m=50,
                                target_longitude=104.1, target_latitude=30.5), token)
    check(status == 201 and task['revision'] == 1, 'triangle task WGS84 target')
    task_id = task['id']
    check(request(port, f'/api/v1/triangle-tasks/{task_id}/start', 'POST', {}, token)[1]['task_status'] == 'checking', 'triangle guarded start')
    path = f'/api/v1/device-ingest/EIE-901/triangle-tasks/{task_id}/confirm'
    check(request(port, path, 'POST', dict(state='deploying', expected_revision=2), hardware_token)[1]['revision'] == 3, 'triangle device transition')
    proof = dict(state='deployed', expected_revision=3, actual_longitude=104.1, actual_latitude=30.5)
    status, deployed = request(port, path, 'POST', proof, hardware_token)
    check(status == 200 and deployed['position_error_m'] == 0 and deployed['revision'] == 4, 'triangle measured arrival')
    check(request(port, path, 'POST', proof, hardware_token)[1]['revision'] == 4, 'triangle duplicate proof is idempotent')
    check(request(port, path, 'POST', {**proof, 'actual_longitude': 104.2}, hardware_token)[0] == 409, 'triangle changed duplicate proof conflicts')
    check(request(port, f'/api/v1/triangle-tasks/{task_id}/request-return', 'POST', {}, token)[1]['task_status'] == 'return_requested', 'triangle return requested')
    check(request(port, path, 'POST', dict(state='returning', expected_revision=5), hardware_token)[1]['revision'] == 6, 'triangle device returning')
    completed = dict(state='completed', expected_revision=6, actual_longitude=104.1, actual_latitude=30.5)
    check(request(port, path, 'POST', completed, hardware_token)[1]['task_status'] == 'completed', 'triangle measured completion')
    alarm_path = '/api/v1/device-ingest/EIE-901/alarms'
    report = dict(sample_id='java-alarm-1', alarm_type='sensor_error', active=True, observed_at=datetime.now(timezone.utc).isoformat())
    status, alarm = request(port, alarm_path, 'POST', report, hardware_token)
    check(status == 200 and alarm['status'] == 'open', 'device evidence opens alarm')
    alarm_id = alarm['id']
    check(request(port, alarm_path, 'POST', report, hardware_token)[1]['revision'] == alarm['revision'], 'alarm sample idempotency')
    check(request(port, alarm_path, 'POST', {**report, 'active': False}, hardware_token)[0] == 409, 'alarm reused sample conflict')
    check(request(port, f'/api/v1/alarms/{alarm_id}/resolve', 'POST', dict(expected_revision=alarm['revision']), token)[0] == 409, 'description cannot substitute for alarm recovery evidence')
    acknowledged = request(port, f'/api/v1/alarms/{alarm_id}/acknowledge', 'POST', dict(expected_revision=alarm['revision']), token)[1]
    recovery = dict(sample_id='java-alarm-2', alarm_type='sensor_error', active=False, observed_at=(datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat())
    status, resolved = request(port, alarm_path, 'POST', recovery, hardware_token)
    check(status == 200 and resolved['status'] == 'resolved', 'fresh field recovery resolves alarm')
    check(request(port, f'/api/v1/alarms/{alarm_id}/close', 'POST', dict(expected_revision=resolved['revision']), token)[1]['status'] == 'closed', 'resolved alarm can close')
    status, timeline = request(port, f'/api/v1/events/{event_id}/timeline', token=token)
    check(status == 200 and any(row['type'] == 'triangle_task' and row['actor_type'] == 'device' for row in timeline), 'SQL timeline preserves actual actor')
    status, history = request(port, f'/api/v1/triangle-tasks/{task_id}/history', token=token)
    check(status == 200 and len(history) == 7, 'triangle history contains only real transitions')
    status, users = request(port, '/api/v1/users', token=token)
    other_id = next(user['id'] for user in users if user['username'] == 'other-fixture')
    change = dict(user_id=other_id, device_id=device_id, expected_user_binding_id=None, expected_device_binding_id=bound['binding_id'])
    status, reassigned = request(port, '/api/v1/device-bindings', 'PUT', change, token)
    check(status == 200 and reassigned['user']['id'] == other_id, 'administrator replaces binding atomically')
    check(request(port, '/api/v1/device-bindings', 'PUT', change, token)[0] == 409, 'stale binding snapshot cannot overwrite newer owner')
    check(request(port, '/api/v1/my-device', token=app_token)[0] == 404, 'previous owner loses device scope')


def run_cone_checks(request, check, engine, schema, port, token, master, slave, event_id):
    from sqlalchemy import text
    with engine.connect() as connection:
        initial_commands = connection.scalar(text(f'SELECT count(*) FROM "{schema}".gateway_commands'))
    status, operation = request(port, '/api/v1/cone-operations', 'POST',
        dict(operation_code='JAVA-CONE-OP', name='Java local operation', event_id=event_id, master_device_id=master), token)
    check(status == 201 and operation['revision'] == 1 and operation['members'][0]['device_operation_status'] == 'assigned', 'legacy cone operation creates bookkeeping reservation')
    identity = operation['id']
    def get():
        return request(port, f'/api/v1/cone-operations/{identity}', token=token)[1]
    def member(device):
        return next(row for row in get()['members'] if row['device_id'] == device)
    def transition(action):
        return request(port, f'/api/v1/cone-operations/{identity}/{action}', 'POST', dict(expected_revision=get()['revision'], local_result_confirmed=True), token)
    status, assigned = request(port, f'/api/v1/cone-operations/{identity}/devices', 'POST',
                              dict(expected_revision=1, device_id=slave, role='slave', sequence_no=1), token)
    check(status == 200 and len(assigned['members']) == 2 and assigned['members'][1]['effective_follow_spacing_m'] == 1.5, 'cone member ordering and inherited spacing')
    check(transition('start-grouping')[1]['operation_status'] == 'grouping', 'local grouping result recorded')
    check(transition('mark-ready')[0] == 409, 'group cannot become ready without fresh member reports')
    hardware_tokens = {}
    positions = {}
    for device, code, latitude in [(master, 'JAVA-M-001', 30.5), (slave, 'JAVA-S-001', 30.50001)]:
        hardware_tokens[device] = request(port, f'/api/v1/devices/{device}/token', 'POST', {}, token)[1]['device_token']
        status, position = request(port, f'/api/v1/device-ingest/{code}/position', 'POST',
                                   dict(latitude=latitude, longitude=104.1, recorded_at=datetime.now(timezone.utc).isoformat(), position_accuracy=1), hardware_tokens[device])
        check(status == 201, 'legacy cone measured position ingestion')
        positions[device] = position['current_status']['position_recorded_at']
    samples = 0
    def report(device, state):
        nonlocal samples
        samples += 1
        code = 'JAVA-M-001' if device == master else 'JAVA-S-001'
        body = dict(operation_id=identity, expected_revision=member(device)['revision'], device_operation_status=state,
                    recorded_at=(datetime.now(timezone.utc) + timedelta(milliseconds=samples)).isoformat())
        if device == master:
            body.update(control_mode='manual_app', control_link_status='connected')
        else:
            body.update(follow_link_status='connected', actual_follow_spacing_m=1.5)
        return request(port, f'/api/v1/device-ingest/{code}/cone-operation-status', 'POST', body, hardware_tokens[device]), body
    check(report(master, 'assigned')[0][0] == 200, 'master authenticates local control measurements')
    check(report(slave, 'assigned')[0][0] == 200, 'slave authenticates local follow measurements')
    check(transition('mark-ready')[1]['operation_status'] == 'ready', 'fresh local grouping can become ready')
    check(transition('start')[1]['operation_status'] == 'active', 'local activation result recorded')
    check(report(master, 'following')[0][0] == 200, 'master follows active bookkeeping lifecycle')
    check(report(slave, 'following')[0][0] == 200, 'slave follows active bookkeeping lifecycle')
    check(report(slave, 'parked')[0][0] == 409, 'ordinary report cannot substitute explicit parking proof')
    proof = dict(expected_revision=member(slave)['revision'], confirmation_id='java-park-1', local_result_confirmed=True, position_recorded_at=positions[slave])
    path = f'/api/v1/cone-operations/{identity}/devices/{slave}/park-confirmation'
    status, parked = request(port, path, 'POST', proof, hardware_tokens[slave])
    check(status == 200 and member(slave)['device_operation_status'] == 'parked', 'explicit parking records measured point')
    check(parked['actual_geometry'] is None, 'one parked point never invents line or polygon')
    check(request(port, path, 'POST', proof, hardware_tokens[slave])[1]['revision'] == parked['revision'], 'parking confirmation retry leaves revisions unchanged')
    check(request(port, path, 'POST', {**proof, 'position_recorded_at': None}, hardware_tokens[slave])[0] == 409, 'changed parking proof conflicts')
    check(transition('start-return')[1]['operation_status'] == 'returning', 'local return result recorded')
    rejoin = dict(expected_revision=member(slave)['revision'], confirmation_id='java-rejoin-1', local_result_confirmed=True, position_recorded_at=positions[slave])
    status, result = request(port, f'/api/v1/cone-operations/{identity}/devices/{slave}/rejoin-confirmation', 'POST', rejoin, hardware_tokens[slave])
    check(status == 200 and member(slave)['device_operation_status'] == 'rejoining', 'explicit local rejoin proof')
    check(report(master, 'returning')[0][0] == 200, 'master returning report')
    check(report(slave, 'returning')[0][0] == 200, 'rejoined slave returning report')
    check(report(master, 'returned')[0][0] == 200, 'master return requires actual position')
    (status, returned), packet = report(slave, 'returned')
    check(status == 200, 'slave return requires actual position')
    check(request(port, '/api/v1/device-ingest/JAVA-S-001/cone-operation-status', 'POST', packet, hardware_tokens[slave])[1]['revision'] == returned['revision'], 'member report retry preserves operation revision')
    check(transition('complete')[1]['operation_status'] == 'completed', 'all measured returns allow operation completion')
    status, history = request(port, f'/api/v1/cone-operations/{identity}/history', token=token)
    check(status == 200 and any(row['action'] == 'park-confirmed' and 'fingerprint' not in row['details'] for row in history), 'cone history retains evidence without private retry digests')
    check(request(port, f'/api/v1/cone-operations/{identity}/master-track', token=token)[0] == 200, 'bounded measured master track')
    with engine.connect() as connection:
        remaining = connection.scalar(text(f'SELECT count(*) FROM "{schema}".cone_operation_devices WHERE operation_status=\'active\''))
        commands = connection.scalar(text(f'SELECT count(*) FROM "{schema}".gateway_commands'))
    check(remaining == 0 and commands == initial_commands, 'cone lifecycle releases reservation and never emits motor commands')


def run_record_checks(request, check, management, business, admin_token, app_token, other_token):
    task = dict(id='java-app-task-record', device_code='JAVA-M-001', lane=0, startedAt=1000, finishedAt=2000, targetM=1.0)
    status, stored = request(business, '/api/v1/tasks', 'POST', task, app_token)
    check(status == 201 and stored['id'].startswith('srv-') and stored['lane'] is None, 'App task record aliases and unknown lane')
    check(request(business, '/api/v1/tasks', 'POST', task, app_token)[0] == 200, 'App record exact retry is idempotent')
    check(request(business, '/api/v1/tasks', 'POST', {**task, 'targetM': 2}, app_token)[0] == 409, 'App record conflict')
    check(request(business, '/api/v1/tasks?from=1500&to=3000', token=app_token)[1]['total'] == 0, 'App record pagination uses measured client time')
    check(request(business, '/api/v1/tasks/java-app-task-record', token=app_token)[1]['id'] == stored['id'], 'App record lookup supports client identifier')
    check(request(business, '/api/v1/tasks/' + stored['id'], token=other_token)[0] == 404, 'App record ownership isolation')
    jpeg = bytes.fromhex('ffd8ffe00002ffd9')
    metadata = dict(id='java-app-snapshot-record', device_code='JAVA-M-001', lane=1, capturedAt=int(time.time()*1000), lat=30.5, lng=104.1)
    boundary = 'java-fixture-boundary'
    multipart = (f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n'.encode() + json.dumps(metadata).encode()
                 + f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="fixture.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode()
                 + jpeg + f'\r\n--{boundary}--\r\n'.encode())
    status, snapshot = request(business, '/api/v1/snapshots', 'POST', token=app_token, raw_body=multipart, content_type=f'multipart/form-data; boundary={boundary}')
    check(status == 201 and snapshot['hasImage'] and not snapshot['placeholder'], 'multipart snapshot stores supplied real JPEG')
    image_path = urllib.parse.urlsplit(snapshot['url']).path
    check(request(business, image_path, token=app_token)[1] == jpeg, 'App owns uploaded image')
    check(request(business, image_path, token=other_token)[0] == 403, 'unpublished image remains private')
    status, risks = request(business, '/api/v1/risks?lat=30.5&lng=104.1&radiusKm=2', token=app_token)
    risk = next(row for row in risks['risks'] if row['id'] == str(snapshot['eventId']))
    check(status == 200 and risk['hasPhoto'] and not risk['confirmed'] and abs(risk['lat']-30.5)<1e-7, 'pending own risk converts WGS84 back to GCJ02 without offset drift')
    other_risks = request(business, '/api/v1/risks', token=other_token)[1]['risks']
    check(not any(row['id'] == str(snapshot['eventId']) for row in other_risks), 'other users cannot see pending worker risks')
    warning = dict(id='java-warning', title='现场预警', eventLabel='施工', lane=1, snapshotId=snapshot['id'])
    status, warning_record = request(business, '/api/v1/warnings', 'POST', warning, app_token)
    check(status == 201 and warning_record['status'] == 'pending' and warning_record['publishedAt'] == 0, 'worker warning requires later publication')
    check(request(management, f"/api/v1/events/{snapshot['eventId']}/activate", 'POST', {}, admin_token)[0] == 200, 'administrator explicitly publishes worker risk')
    check(request(business, image_path, token=other_token)[1] == jpeg, 'published event image available to authenticated App users')
    check(request(business, '/api/v1/feedback', 'POST', dict(id='java-feedback', content='联调反馈'), app_token)[0] == 201, 'App feedback persistence')


def run_udp_checks(request, check, engine, schema, management, business, admin_token, app_token, boot):
    from sqlalchemy import text
    from app.services.udp_video import HEADER, CHUNK_BYTES
    from app.services.app_video_udp import FRAME_HEADER
    import zlib
    with engine.connect() as connection:
        before = connection.execute(text(f'SELECT device_id,last_heartbeat_at FROM "{schema}".device_status ORDER BY device_id')).all()
    status, enabled = request(business, '/api/v1/device/video/start?device_code=JAVA-M-001', 'POST', {}, app_token)
    check(status == 200 and enabled['enabled'], 'App explicitly enables shared preview')
    status, snapshot = request(management, '/status?device_code=JAVA-M-001', token=admin_token)
    udp_port = snapshot['video']['receiver']['port']
    check(snapshot['video']['receiver']['running'] and snapshot['video']['app_udp']['running'], 'both Java UDP listeners run on isolated local ports')
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as app_socket, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as device_socket:
        app_socket.bind(('127.0.0.1', 0)); app_socket.settimeout(3)
        target = '/api/v1/device/video/stream?' + urlencode(dict(device_code='JAVA-M-001', token=app_token, fps=10))
        app_socket.sendto(json.dumps(dict(v=1, t='sub', cid='java-fixture-sub', target=target)).encode(), ('127.0.0.1', business))
        ack = json.loads(app_socket.recv(4096))
        check(ack.get('t') == 'ack' and ack['status'] == 200 and 0 < ack['sid'] <= 0xFFFFFFFF, 'SPV1 subscription is authenticated before binary delivery')
        jpeg = b'\xff\xd8' + bytes(range(256))*8 + b'\xff\xd9'
        packets = []
        count = (len(jpeg) + CHUNK_BYTES - 1)//CHUNK_BYTES
        for index in range(count):
            payload = jpeg[index*CHUNK_BYTES:(index+1)*CHUNK_BYTES]
            packets.append(HEADER.pack(b'SCU1', 1, 0, HEADER.size, b'JAVA-M-001'.ljust(24,b'\0'), boot.encode(),
                           0xF1234567, len(jpeg), zlib.crc32(jpeg), 10, index, count, len(payload), 0) + payload)
        for packet in reversed(packets):
            device_socket.sendto(packet, ('127.0.0.1', udp_port))
        fragments = {}
        expected = None
        while expected is None or len(fragments) < expected:
            packet = app_socket.recv(4096)
            check(packet.startswith(b'SPV1'), 'authenticated App receives binary SPV1 packet')
            magic, version, flags, sid, sequence, total, index, fragment_count, size = FRAME_HEADER.unpack_from(packet)
            check(version == 1 and flags == 1 and sid == ack['sid'] and total == len(jpeg) and size == len(packet)-FRAME_HEADER.size and size <= 1176, 'SPV1 network-byte-order header matches Python firmware contract')
            fragments[index] = packet[FRAME_HEADER.size:]; expected = fragment_count
        check(b''.join(fragments[index] for index in range(expected)) == jpeg, 'SCU1 reordered fragments relay exact validated JPEG through SPV1')
        check(request(business, '/api/v1/device/video/snapshot.jpg?device_code=JAVA-M-001', token=app_token)[1] == jpeg, 'HTTP preview shares the same verified UDP frame')
        player = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with player.open(f'http://127.0.0.1:{business}' + target, timeout=3) as stream:
            check('boundary=frame' in stream.headers['Content-Type'], 'App MJPEG preserves its frame boundary')
            check(stream.readline() == b'--frame\r\n', 'small live JPEG is flushed immediately to App stream')
            frame_headers = {}
            while True:
                line = stream.readline()
                if line == b'\r\n':
                    break
                name, value = line.decode().split(':', 1)
                frame_headers[name.lower()] = value.strip()
            check(stream.read(int(frame_headers['content-length'])) == jpeg, 'App MJPEG sends the exact complete verified frame')
            check(request(business, '/api/v1/device/video/stop?device_code=JAVA-M-001', 'POST', {}, app_token)[1]['enabled'] is False, 'App stop invalidates media generation')
            check(b'--frame--' in stream.read(), 'App stop closes an already-open MJPEG response')
        error = json.loads(app_socket.recv(4096))
        check(error.get('t') == 'err' and error['status'] == 503, 'old App UDP viewer stops after generation changes')
        for packet in packets:
            device_socket.sendto(packet, ('127.0.0.1', udp_port))
    with engine.connect() as connection:
        after = connection.execute(text(f'SELECT device_id,last_heartbeat_at FROM "{schema}".device_status ORDER BY device_id')).all()
    check(before == after, 'UDP packets never renew physical device heartbeat')


def run_diagnostics_checks(request, check, management, business, admin_token, app_token):
    prefix = '/api/v1/port-debug'
    check(request(management, prefix, token=app_token)[0] == 403, 'App cannot access administrator diagnostics')
    check(request(business, prefix, token=app_token)[0] == 404, 'business entry does not expose administrator diagnostics')
    check(request(management, '/api/v1/gateway/overview', token=admin_token)[0] == 200, 'management overview reads migrated business records')
    status, error = request(business, '/device/exchange', 'POST', dict(device_code='JAVA-M-001'))
    check(status == 400 and isinstance(error['error'], str), 'native firmware errors preserve direct string error contract')
    marker = 'java-diagnostic-fixture'
    for protocol in ('http', 'tcp', 'udp'):
        port = free_udp_port() if protocol == 'udp' else free_port()
        request(management, prefix + '/messages', 'DELETE', token=admin_token)
        try:
            status, listener = request(management, prefix + '/start', 'POST', dict(protocol=protocol, host='127.0.0.1', port=port), admin_token)
            check(status == 200 and listener['running'], f'diagnostics {protocol} starts on isolated port')
            body = json.dumps(dict(message=marker, password='fixture-only-secret')).encode()
            if protocol == 'http':
                check(request(port, '/capture', 'POST', raw_body=body)[1]['debug_only'], 'debug HTTP receiver never dispatches business commands')
            elif protocol == 'tcp':
                with socket.create_connection(('127.0.0.1', port), timeout=2) as sender:
                    sender.sendall(body)
            else:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                    sender.sendto(body, ('127.0.0.1', port))
            messages = []
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                messages = request(management, prefix + '/messages', token=admin_token)[1]['messages']
                if marker in json.dumps(messages):
                    break
                time.sleep(.02)
            contents = json.dumps(messages)
            check(marker in contents and 'fixture-only-secret' not in contents, f'{protocol} capture redacts credential values')
        finally:
            check(request(management, prefix + '/stop', 'POST', {}, admin_token)[1]['running'] is False, f'diagnostics {protocol} stops and releases listener')
    request(business, '/api/v1/auth/profile', token=app_token)
    traces = request(management, prefix + '/messages?source=business&limit=500', token=admin_token)[1]['messages']
    check(any(row.get('path') == '/api/v1/auth/profile' and row.get('identity_verified') for row in traces), 'business traces record authenticated identity')
    check(app_token not in json.dumps(traces), 'HTTP trace never retains access tokens')
    check(any(row.get('command_id') and row.get('port') == management and row.get('path') == '/command' for row in traces), 'observer correlates command IDs with actual management listener port')
    check(any(row.get('path') == '/api/v1/device/status' and row.get('device_code') == 'JAVA-M-001' and row.get('client_kind') == 'app' and row.get('identity_verified') for row in traces), 'observer attributes App GET requests to authenticated user and device')
    multipart = [row for row in traces if row.get('path') == '/api/v1/snapshots' and row.get('content_type', '').startswith('multipart/')]
    check(bool(multipart) and all(json.loads(row['content']).get('image', {}).get('bytes', 0) > 0 for row in multipart), 'observer previews multipart fields and actual image size without JPEG data')


def run_socket_checks(request, check, management, business, admin_token, app_token, other_token):
    from websockets.sync.client import connect
    from websockets.exceptions import ConnectionClosed
    with connect(f'ws://127.0.0.1:{management}/ws/realtime', proxy=None, open_timeout=5) as global_stream, \
         connect(f'ws://127.0.0.1:{business}/ws/realtime', proxy=None, open_timeout=5) as owned_stream, \
         connect(f'ws://127.0.0.1:{business}/ws/realtime', proxy=None, open_timeout=5) as other_stream:
        for stream, token, scope in [(global_stream, admin_token, 'global'), (owned_stream, app_token, 'user'), (other_stream, other_token, 'user')]:
            stream.send(json.dumps(dict(type='authenticate', token=token)))
            ready = json.loads(stream.recv(timeout=3))
            check(ready['type'] == 'ready' and ready['data']['scope'] == scope, f'WebSocket authenticates {scope} scope on first frame')
        sample = dict(device_code='JAVA-M-001', device_type='master_cone', sample_id='java-ws-position', latitude=30.51, longitude=104.12,
                      recorded_at=datetime.now(timezone.utc).isoformat(), coordinate_system='WGS84')
        check(request(business, '/api/v1/device/position', 'POST', sample, app_token)[0] == 201, 'committed App position generates realtime notification')
        for stream in (global_stream, owned_stream):
            deadline = time.monotonic() + 3
            while True:
                message = json.loads(stream.recv(timeout=max(.01, deadline - time.monotonic())))
                if message['type'] == 'device_position_updated' or time.monotonic() >= deadline:
                    break
            check(message['type'] == 'device_position_updated' and message['sequence'] > 0, 'both HTTP entrypoints share committed realtime events')
        try:
            other_stream.recv(timeout=.2)
        except TimeoutError:
            check(True, 'unbound App stream cannot observe another device notification')
        else:
            check(False, 'unexpected cross-user realtime notification')
        request(business, '/api/v1/auth/logout', 'POST', {}, other_token)
        try:
            other_stream.send(json.dumps(dict(type='ping')))
            other_stream.recv(timeout=3)
        except ConnectionClosed:
            check(True, 'session revocation closes realtime stream before next outbound message')
        else:
            check(False, 'revoked realtime session remained usable')
    with connect(f'ws://127.0.0.1:{business}/ws/realtime?token=forbidden', proxy=None, open_timeout=5) as stream:
        try:
            stream.recv(timeout=3)
        except ConnectionClosed as error:
            check(error.rcvd is not None and error.rcvd.code == 4400, 'WebSocket rejects query-string authentication')
        else:
            check(False, 'WebSocket accepted query credentials')


if __name__ == '__main__':
    main()
