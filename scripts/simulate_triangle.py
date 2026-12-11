"""REST movement simulator; never prints or puts device tokens in CLI arguments."""
import argparse
from contextlib import ExitStack
from pathlib import Path
import sys
from datetime import datetime, timezone
from getpass import getpass
import json
import math
import os
import time
from urllib.parse import urlparse, quote
from urllib.request import Request
from urllib.error import HTTPError
from simulate_cones import Demo, local_http
from verify_runtime import check_health, local_origin, realtime_url


def reports(steps, longitude, latitude):
    yield 'standby', longitude, latitude
    for i in range(1, steps + 1):
        yield 'deploying', longitude + i * 0.00002, latitude + i * 0.00001
    yield 'deployed', longitude + steps * 0.00002, latitude + steps * 0.00001
    for i in range(steps - 1, -1, -1):
        yield 'returning', longitude + i * 0.00002, latitude + i * 0.00001
    yield 'returned', longitude, latitude


def post(base_url, device_code, token, endpoint, data):
    request = Request(f'{base_url}/api/v1/device-ingest/{quote(device_code, safe="")}/{endpoint}', data=json.dumps(data).encode(), headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}, method='POST')
    with local_http().open(request, timeout=15) as response:
        result = json.load(response)
        if not isinstance(result, dict):
            raise ValueError('Unexpected report response')
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Simulate an explicitly selected triangle device')
    parser.add_argument('--base-url', '--base_url', default='http://127.0.0.1:8000')
    parser.add_argument('--device-code', '--device_code', default='Triangle-001')
    parser.add_argument('--device-token', '--device_token', action='store_true', help='Prompt for device token with hidden input; never accepts a CLI secret')
    parser.add_argument('--prepare', action='store_true', help='Explicitly register a new demo triangle and keep its issued token in memory; existing device is never changed')
    parser.add_argument('--verify', action='store_true', help='Authenticate WebSocket observer and verify committed PostGIS rows for every point')
    parser.add_argument('--task', action='store_true', help='Create a separate road event and triangle task; simulate authenticated task lifecycle; requires --verify')
    parser.add_argument('--close-event', action='store_true', help='Explicitly close only the new demo event after proving task/event independence; requires --task --verify')
    parser.add_argument('--steps', type=int, default=12)
    parser.add_argument('--interval', type=float, default=1)
    parser.add_argument('--longitude', type=float, default=116.4)
    parser.add_argument('--latitude', type=float, default=39.9)
    args = parser.parse_args(argv)
    parsed = urlparse(args.base_url)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {'', '/'}:
        parser.error('base_url must be an HTTP(S) origin without credentials')
    if not 1 <= args.steps <= 1000 or not math.isfinite(args.interval) or not 0.1 <= args.interval <= 60:
        parser.error('steps 1..1000; interval 0.1..60 seconds')
    if not math.isfinite(args.longitude) or not math.isfinite(args.latitude) or not -180 <= args.longitude <= 180 - args.steps * .00002 or not -90 <= args.latitude <= 90 - args.steps * .00001:
        parser.error('route coordinates exceed EPSG:4326 bounds')
    if (args.prepare or args.task) and not args.verify:
        parser.error('--prepare/--task require --verify; preparation requires admin, task operations require operator/admin')
    if args.close_event and not (args.task and args.verify):
        parser.error('--close-event requires --task --verify')
    if args.verify:
        try:
            args.base_url=local_origin(args.base_url)
        except argparse.ArgumentTypeError:
            parser.error('--verify only supports local HTTP(S) origins without credentials')
        if sys.version_info[:2]!=(3,11) or Path(sys.prefix).name!='riskplatform':
            parser.error('Verification requires Conda riskplatform / Python 3.11')
        try:
            check_health(args.base_url)
        except Exception as error:
            raise SystemExit(f'Simulation preflight failed ({type(error).__name__}); no credentials requested or demo writes sent.') from None
    token = None if args.prepare else (getpass('Device token (hidden): ') if args.device_token else os.environ.get('DEVICE_TOKEN') or getpass('Device token (hidden): '))
    if token is not None and (not token.startswith('rip_device_') or len(token) > 128):
        raise SystemExit('An independent device token is required; do not use a Web JWT.')
    try:
        with ExitStack() as stack:
            observer = None
            connection = None
            task = None
            web_token = None
            event_id = None
            task_messages = []
            if args.verify:
                from websockets.sync.client import connect
                sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
                from app.db.session import get_engine
                from sqlalchemy import text
                connection = stack.enter_context(get_engine().connect())
                username = input('Web observer username: ').strip()
                password = getpass('Web observer password (hidden): ')
                request = Request(args.base_url.rstrip('/') + '/api/v1/auth/login', data=json.dumps({'username': username, 'password': password}).encode(), headers={'Content-Type': 'application/json'}, method='POST')
                with local_http().open(request, timeout=15) as response:
                    login = json.load(response)
                password = None
                web_token = login['access_token']
                if args.prepare:
                    # POST conflicts leave existing hardware and tokens untouched.
                    request = Request(args.base_url.rstrip('/') + '/api/v1/devices', data=json.dumps({'device_code': args.device_code, 'name': '演示三角警示牌（独立模拟）', 'device_type': 'triangle'}).encode(), headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + login['access_token']}, method='POST')
                    with local_http().open(request, timeout=15) as response:
                        device = json.load(response)
                    request = Request(args.base_url.rstrip('/') + f"/api/v1/devices/{device['id']}/token", data=b'', headers={'Authorization': 'Bearer ' + login['access_token']}, method='POST')
                    with local_http().open(request, timeout=15) as response:
                        token = json.load(response)['device_token']
                if args.task:
                    import secrets
                    def web_request(path, data=None):
                        request = Request(args.base_url.rstrip('/') + '/api/v1/' + path, data=json.dumps(data).encode() if data is not None else None, headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + web_token}, method='POST' if data is not None else 'GET')
                        with local_http().open(request, timeout=15) as response: return json.load(response)
                    devices = web_request('devices?limit=200')
                    # Device list is paginated; search all pages rather than assume first page.
                    offset = 200
                    while len(devices) >= offset and offset <= 100000:
                        page = web_request(f'devices?limit=200&offset={offset}')
                        devices.extend(page)
                        if len(page) < 200: break
                        offset += 200
                    hardware = next((d for d in devices if d['device_code'] == args.device_code), None)
                    if not hardware or hardware['device_type'] != 'triangle' or not hardware['enabled']:
                        raise ValueError('Task requires an enabled triangle device')
                    # Verify the device credential and occupancy before creating
                    # a persistent demo event/task; no guessed tokens or resets.
                    request = Request(args.base_url.rstrip('/') + f"/api/v1/device-ingest/{quote(args.device_code, safe='')}/triangle-tasks?active_only=true", headers={'Authorization':'Bearer ' + token})
                    with local_http().open(request, timeout=15) as response:
                        if json.load(response): raise ValueError('Selected device already has an active task')
                    suffix = secrets.token_hex(8)
                    event = web_request('events', {'event_code': 'TriangleDemo-' + suffix, 'event_type': 'vehicle_breakdown', 'title': '三角警示牌闭环演示', 'longitude': args.longitude, 'latitude': args.latitude})
                    event_id = event['id']
                    event = web_request(f'events/{event_id}/activate', {})
                    target_lon = args.longitude + args.steps * .00002
                    target_lat = args.latitude + args.steps * .00001
                    distance = connection.scalar(text('SELECT ST_Distance(ST_SetSRID(ST_MakePoint(:x1,:y1),4326)::geography, ST_SetSRID(ST_MakePoint(:x2,:y2),4326)::geography)'), {'x1': args.longitude, 'y1': args.latitude, 'x2': target_lon, 'y2': target_lat})
                    task = web_request('triangle-tasks', {'task_code': 'TriangleTask-' + suffix, 'device_id': hardware['id'], 'event_id': event_id, 'road_scene': 'vehicle_breakdown', 'traffic_direction': '演示路线东北方向', 'target_distance_m': distance, 'target_longitude': target_lon, 'target_latitude': target_lat})
                    print('Demo task created:', task['task_code'], '; associated event remains separately managed.')
                ws_url = realtime_url(args.base_url)
                observer = stack.enter_context(connect(ws_url, open_timeout=10, proxy=None))
                observer.send(json.dumps({'type': 'authenticate', 'token': login['access_token']}))
                login = None
                if json.loads(observer.recv(timeout=10))['type'] != 'ready':
                    raise ValueError('Observer authentication failed')
            verified = 0
            task_state = 'created'
            for work, longitude, latitude in reports(args.steps, args.longitude, args.latitude):
                if task and work == 'deploying' and task_state == 'created':
                    task = web_request(f"triangle-tasks/{task['id']}/start", {})
                    task = post(args.base_url.rstrip('/'), args.device_code, token, f"triangle-tasks/{task['id']}/confirm", {'state': 'deploying', 'expected_revision': task['revision']})
                    task_state = 'deploying'
                if task and work == 'returning' and task_state == 'deployed':
                    task = web_request(f"triangle-tasks/{task['id']}/request-return", {})
                    task = post(args.base_url.rstrip('/'), args.device_code, token, f"triangle-tasks/{task['id']}/confirm", {'state': 'returning', 'expected_revision': task['revision']})
                    task_state = 'returning'
                post(args.base_url.rstrip('/'), args.device_code, token, 'status', {'work_status': work, 'battery': 80})
                position = post(args.base_url.rstrip('/'), args.device_code, token, 'position', {'longitude': longitude, 'latitude': latitude, 'speed': 0 if work in {'standby', 'deployed', 'returned'} else 1, 'heading': 45 if work != 'returning' else 225, 'position_accuracy': 0.5, 'recorded_at': datetime.now(timezone.utc).isoformat()})
                if not position.get('current_position_updated'):
                    raise ValueError('Simulation did not update current device position')
                if observer:
                    deadline = time.monotonic() + 10
                    status_seen = False
                    while True:
                        message = json.loads(observer.recv(timeout=max(.01, deadline - time.monotonic())))
                        payload = message.get('data', {})
                        if task and payload.get('triangle_task', {}).get('id') == task['id']:
                            task_messages.append(payload['triangle_task']['task_status'])
                        if payload.get('device', {}).get('device_code') != args.device_code:
                            if time.monotonic() >= deadline: raise TimeoutError()
                            continue
                        if message['type'] == 'device_status_updated' and payload['status']['work_status'] == work:
                            status_seen = True
                        if message['type'] == 'device_position_updated' and payload['position']['id'] == position['position']['id']:
                            if not status_seen or any(abs(actual - expected) > 1e-8 for actual, expected in zip(payload['current_status']['current_position']['coordinates'], [longitude, latitude])):
                                raise ValueError('Realtime state/position mismatch')
                            break
                    # The observer must see the same already-committed row from
                    # a distinct SQLAlchemy connection, not an in-memory object.
                    row = connection.execute(text('SELECT ST_X(p.position), ST_Y(p.position), ST_SRID(p.position) FROM device_positions p JOIN devices d ON d.id=p.device_id WHERE p.id=:id AND d.device_code=:code'), {'id': position['position']['id'], 'code': args.device_code}).one()
                    if tuple(row) != (longitude, latitude, 4326):
                        raise ValueError('PostGIS committed row mismatch')
                    verified += 1
                if task and work in {'deployed','returned'}:
                    task_state = 'deployed' if work == 'deployed' else 'completed'
                    task = post(args.base_url.rstrip('/'), args.device_code, token, f"triangle-tasks/{task['id']}/confirm", {'state': task_state, 'expected_revision': task['revision'], 'actual_longitude': longitude, 'actual_latitude': latitude})
                print(f'{args.device_code}: {work}, position committed ({longitude:.6f}, {latitude:.6f})')
                time.sleep(args.interval)
            if task:
                deadline = time.monotonic() + 10
                while not task_messages or task_messages[-1] != 'completed':
                    message = json.loads(observer.recv(timeout=max(.01, deadline - time.monotonic())))
                    item = message.get('data', {}).get('triangle_task', {})
                    if item.get('id') == task['id']: task_messages.append(item['task_status'])
                    if time.monotonic() >= deadline: raise TimeoutError()
                if task_messages != ['checking','deploying','deployed','return_requested','returning','completed']:
                    raise ValueError('Task realtime lifecycle mismatch')
                final = web_request(f"triangle-tasks/{task['id']}")
                event = web_request(f'events/{event_id}')
                row = connection.execute(text('SELECT t.task_status, ST_X(t.actual_position), ST_Y(t.actual_position), ST_SRID(t.target_position), ST_SRID(t.actual_position), e.event_status, t.returned_at IS NOT NULL, t.completed_at IS NOT NULL FROM triangle_tasks t JOIN events e ON e.id=t.event_id WHERE t.id=:id'), {'id': task['id']}).one()
                if final['task_status'] != 'completed' or event['event_status'] != 'active' or tuple(row) != ('completed', args.longitude, args.latitude, 4326, 4326, 'active', True, True):
                    raise ValueError('Task completion changed event or committed position mismatch')
                print('PASS: task created → checking → deploying → deployed → return_requested → returning → completed; independent PostGIS read confirms event remains active.')
            if observer:
                print(f'PASS: {verified} movement reports matched authenticated WebSocket delivery and independent PostGIS reads. Browser marker movement must also be checked.')
            if args.close_event:
                Demo(args.base_url.rstrip('/'),connection,observer,text,web_token).close_event(event_id)
    except HTTPError as error:
        raise SystemExit(f'Simulation stopped: HTTP {error.code}; check login/role, device credentials, occupancy and migration. Existing devices are never overwritten; secrets withheld.') from None
    except Exception as error:
        raise SystemExit(f'Simulation failed ({type(error).__name__}); check device credentials, API and database. Secrets withheld.') from None



if __name__ == '__main__':
    main()
