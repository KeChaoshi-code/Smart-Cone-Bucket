"""Receiver contracts, actual native loopback sockets, and admin authorization."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.core.errors import APIError
from app.services.port_debug import CAPACITY, HTTP_BODY_LIMIT, PREVIEW_BYTES, PortMonitor, preview


class BufferTests(unittest.TestCase):
    def test_json_exposes_binding_code_and_redacts_other_credentials_recursively(self):
        content, encoding, clipped = preview(json.dumps({
            'device_code': 'TEST-001', 'password': 'private-password',
            'nested': [{'accessToken': 'private-token', 'api_key': 'private-key', 'binding_code': '123456'}],
        }).encode())
        self.assertEqual(encoding, 'json')
        self.assertFalse(clipped)
        self.assertIn('TEST-001', content)
        for private in ['private-password', 'private-token', 'private-key']:
            self.assertNotIn(private, content)
        self.assertEqual(json.loads(content)['password'], '[REDACTED]')
        self.assertEqual(json.loads(content)['nested'][0]['binding_code'], '123456')

    def test_binding_code_exception_is_exact_and_does_not_change_persistent_audit(self):
        from app.services.audit import safe
        code = 'rip_device_test-binding-code'
        payload = {'binding_code': code, 'binding_code_hash': 'private-hash',
                   'old_binding_code': 'private-old-code',
                   'nested': {'binding_code': {'password': 'private-nested-password', 'binding_code': '654321'}}}
        shown = json.loads(preview(json.dumps(payload).encode())[0])
        self.assertEqual(shown['binding_code'], code)
        self.assertEqual(shown['binding_code_hash'], '[REDACTED]')
        self.assertEqual(shown['old_binding_code'], '[REDACTED]')
        self.assertEqual(shown['nested']['binding_code'], {'password': '[REDACTED]', 'binding_code': '654321'})
        self.assertNotIn('private-', json.dumps(shown))
        self.assertNotIn(code, json.dumps(safe(payload)))
        self.assertNotIn('binding_code', safe(payload))

    def test_binary_preview_and_text_are_bounded(self):
        content, encoding, clipped = preview(b'\xff\x00')
        self.assertEqual((content, encoding, clipped), ('ff 00', 'hex', False))
        content, encoding, clipped = preview(json.dumps({'message': 'x' * 20000}).encode())
        self.assertLessEqual(len(content.encode()), PREVIEW_BYTES)
        self.assertTrue(clipped)
        content, encoding, clipped = preview(b'{"message":"\\ud800"}')
        self.assertEqual(json.loads(content)['message'], '?')
        self.assertEqual(encoding, 'json')

    def test_invalid_json_and_unstructured_credentials_are_omitted(self):
        for value in [b'{"password":"private-partial', b'password=private-plaintext',
                      b'[[[[[', b'{"value":NaN}']:
            self.assertNotIn('private-', preview(value)[0])

    def test_capacity_cursor_filter_and_clear_generation(self):
        monitor = PortMonitor()
        for index in range(CAPACITY + 5):
            monitor.record(f'message-{index}'.encode(), ('127.0.0.1', 1000))
        self.assertEqual(monitor.state()['retained'], CAPACITY)
        self.assertEqual(monitor.state()['evicted'], 5)
        batch = monitor.messages(0, 500)
        self.assertEqual(batch['missed'], 5)
        self.assertEqual(batch['cursor'], 505)
        self.assertEqual(len(monitor.messages(500)['messages']), 5)
        self.assertEqual(len(monitor.messages(query='message-504')['messages']), 1)
        old_id = monitor.buffer_id
        monitor.clear()
        monitor.record(b'after-clear', ('127.0.0.1', 1000))
        batch = monitor.messages(505, 500, buffer_id=old_id)
        self.assertNotEqual(old_id, batch['state']['buffer_id'])
        self.assertEqual(batch['missed'], 0)
        self.assertEqual(batch['messages'][0]['content'], 'after-clear')

    def test_restart_with_larger_sequence_still_delivers_new_buffer(self):
        previous = PortMonitor()
        fresh = PortMonitor()
        for _ in range(5):
            fresh.record(b'new-worker', ('127.0.0.1', 1000))
        self.assertEqual(len(fresh.messages(2, 500, buffer_id=previous.buffer_id)['messages']), 5)


class BusinessTraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_source_comes_from_request_state_not_body_or_headers(self):
        from starlette.requests import Request
        from app.services.business_trace import trace_fields, trace_user
        scope = {'type': 'http', 'path': '/api/v1/device/status', 'state': {}}
        request = Request(scope)
        trace_user(request, {'id': 7, 'username': 'real-app'}, 'app', 'private-session-id')
        fields = trace_fields(scope, b'{"username":"spoofed","user_id":99}', b'', {'deviceId': 'CONE-1'}, 'app', {}, 200)
        self.assertEqual((fields['username'], fields['user_id']), ('real-app', 7))
        self.assertTrue(fields['identity_verified'])
        self.assertEqual(fields['device_code'], 'CONE-1')
        self.assertEqual(len(fields['app_session_ref']), 12)
        self.assertNotIn('private-session-id', json.dumps(fields))
        trace_user(request, {'id': 7, 'username': 'real-app'}, 'app', 'different-login')
        self.assertNotEqual(fields['app_session_ref'], scope['state']['trace_identity']['app_session_ref'])
        unverified = trace_fields({'path': '/api/v1/auth/login'}, b'{"username":"claimed","user_id":99}', b'', {}, 'app', {}, 401)
        self.assertFalse(unverified['identity_verified'])
        self.assertNotIn('user_id', unverified)
        self.assertNotIn('username', unverified)
        self.assertEqual(unverified['claimed_username'], 'claimed')

    async def test_device_sources_include_scv0_path_and_media_headers(self):
        from app.services.business_trace import trace_fields
        meta = json.dumps({'device_id': 'CONE-2', 'device_type': 'master_cone', 'image_id': 'frame-1'}).encode()
        fields = trace_fields({'path': '/device/video-chunk'}, b'SCV0' + len(meta).to_bytes(2, 'big') + meta + b'jpeg', b'', {}, 'app', {}, 200)
        self.assertEqual((fields['client_kind'], fields['device_code'], fields['image_id']), ('device', 'CONE-2', 'frame-1'))
        path = trace_fields({'path': '/api/v1/gateway/devices/CONE-3/command'}, b'{}', b'{"command_id":"cmd-1"}', {}, 'web', {}, 202)
        self.assertEqual((path['device_code'], path['command_id']), ('CONE-3', 'cmd-1'))
        media = trace_fields({'path': '/video/frame'}, b'', b'', {}, 'app', {b'x-device-id': b'CONE-4'}, 200)
        self.assertEqual(media['device_code'], 'CONE-4')
        numeric = trace_fields({'path': '/api/v1/devices/123/status'}, b'', b'', {}, 'web', {}, 200)
        self.assertNotIn('device_code', numeric)
        assigned = trace_fields({'path': '/api/v1/device-bindings'}, b'{"device_id":123}',
            b'{"device":{"device_code":"CONE-3","device_type":"master_cone"}}', {}, 'web', {}, 200)
        self.assertEqual(assigned['device_code'], 'CONE-3')
        failed = trace_fields({'path': '/device/exchange'}, b'{', b'{"device_id":"DEFAULT"}', {}, 'app', {}, 400)
        self.assertNotIn('device_code', failed)

    async def test_middleware_tees_original_bodies_and_redacts_recorded_metadata(self):
        from app.services.business_trace import BusinessTraceMiddleware
        from app.services.port_debug import PortMonitor
        body = b'{"device_code":"CONE-1","password":"request-private","binding_code":"123456"}'
        response = b'{"command_id":"cmd-1","token":"response-private","binding_code":"654321"}'
        monitor = PortMonitor()
        received, sent = [], []
        async def endpoint(scope, receive, send):
            received.append(await receive())
            await send({'type': 'http.response.start', 'status': 200, 'headers': [(b'content-type', b'application/json')]})
            await send({'type': 'http.response.body', 'body': response})
        async def receive():
            return {'type': 'http.request', 'body': body, 'more_body': False}
        async def send(value):
            sent.append(value)
        scope = dict(type='http', path='/device/exchange', method='POST', client=('127.0.0.1', 1234), server=('0.0.0.0', 8082),
                     headers=[(b'content-type', b'application/json'), (b'authorization', b'Bearer header-private')],
                     query_string=b'token=query-private&binding_code=112233')
        with patch('app.services.business_trace.business_monitor', monitor):
            await BusinessTraceMiddleware(endpoint, default_client_kind='app')(scope, receive, send)
        self.assertEqual(received[0]['body'], body)
        self.assertEqual(sent[-1]['body'], response)
        row = monitor.rows[-1]
        self.assertEqual((row['device_code'], row['command_id'], row['client_kind']), ('CONE-1', 'cmd-1', 'device'))
        self.assertIn((b'x-trace-id', row['trace_id'].encode()), sent[0]['headers'])
        self.assertNotIn('private', json.dumps(row))
        self.assertEqual(json.loads(row['content'])['binding_code'], '123456')
        self.assertEqual(json.loads(row['response_content'])['binding_code'], '654321')
        self.assertEqual(row['query']['binding_code'], '112233')


class ReceiverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.monitor = PortMonitor()
        self.addAsyncCleanup(self.monitor.stop)

    async def wait_for_rows(self, count):
        async with asyncio.timeout(2):
            while len(self.monitor.rows) < count:
                await asyncio.sleep(.01)

    async def test_actual_http_listener_captures_json_metadata_and_redacts(self):
        state = await self.monitor.start('http', '127.0.0.1', 0)
        async with httpx.AsyncClient(trust_env=False) as client:
            result = await client.post(f"http://127.0.0.1:{state['port']}/device?token=query-private&device=TEST-001",
                                       json={'message': 'hello', 'password': 'body-private'},
                                       headers={'Authorization': 'Bearer header-private', 'Cookie': 'private-cookie',
                                                'X-Forwarded-For': '192.0.2.5'})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()['debug_only'])
        row = self.monitor.rows[0]
        self.assertEqual(row['method'], 'POST')
        self.assertEqual(row['path'], '/device')
        self.assertTrue(row['source'].startswith('127.0.0.1:'))
        self.assertEqual(row['query']['token'], '[REDACTED]')
        self.assertNotIn('private', json.dumps(row))
        self.assertEqual(json.loads(row['content'])['message'], 'hello')
        await self.monitor.stop()
        restarted = await self.monitor.start('http', '127.0.0.1', state['port'])
        self.assertTrue(restarted['running'])

    async def test_http_large_body_is_rejected_without_partial_secret(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.monitor.receiver), base_url='http://test') as client:
            response = await client.post('/large', content=b'x' * (HTTP_BODY_LIMIT + 1))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.monitor.rows[0]['content'], '')
        self.assertEqual(self.monitor.rows[0]['status'], 413)

    async def test_actual_tcp_listener_and_stop_close_connection(self):
        state = await self.monitor.start('tcp', '127.0.0.1', 0)
        reader, writer = await asyncio.open_connection('127.0.0.1', state['port'])
        try:
            writer.write(b'{"device_code":"TEST-001","message":"hello"}\n')
            await writer.drain()
            await self.wait_for_rows(1)
            self.assertEqual(json.loads(self.monitor.rows[0]['content'])['device_code'], 'TEST-001')
            self.assertEqual(self.monitor.state()['clients'], 1)
            await self.monitor.stop()
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b'')
            self.assertEqual(self.monitor.state()['clients'], 0)
            restarted = await self.monitor.start('tcp', '127.0.0.1', state['port'])
            self.assertTrue(restarted['running'])
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_actual_udp_listener_preserves_datagram_boundary(self):
        state = await self.monitor.start('udp', '127.0.0.1', 0)
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            asyncio.DatagramProtocol, remote_addr=('127.0.0.1', state['port']))
        try:
            transport.sendto(b'first')
            transport.sendto(b'\xff\x00')
            await self.wait_for_rows(2)
            self.assertEqual([row['content'] for row in self.monitor.rows], ['first', 'ff 00'])
        finally:
            transport.close()

    async def test_occupied_port_does_not_terminate_main_process(self):
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', 0))
            for protocol in ['http', 'tcp']:
                with self.assertRaises(APIError) as raised:
                    await self.monitor.start(protocol, '127.0.0.1', occupied.getsockname()[1])
                self.assertEqual(raised.exception.code, 'DEBUG_PORT_UNAVAILABLE')
                self.assertFalse(self.monitor.running)

    async def test_repeated_start_and_protocol_change_require_stop(self):
        state = await self.monitor.start('tcp', '127.0.0.1', 0)
        same = await self.monitor.start('tcp', '127.0.0.1', state['port'])
        self.assertEqual(same['port'], state['port'])
        with self.assertRaises(APIError) as raised:
            await self.monitor.start('udp', '127.0.0.1', state['port'])
        self.assertEqual(raised.exception.code, 'DEBUG_ALREADY_LISTENING')
        await self.monitor.stop()
        await self.monitor.start('udp', '127.0.0.1', state['port'])


class DebugAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.main import app
        from app.api.dependencies import current_user
        self.app = app
        self.user = SimpleNamespace(id=1, role='admin')
        old = app.dependency_overrides.copy()
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(old)))
        app.dependency_overrides[current_user] = lambda: self.user
        self.monitor = PortMonitor()
        self.patch = patch('app.api.port_debug.monitor', self.monitor)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.addAsyncCleanup(self.monitor.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)

    async def test_admin_can_read_clear_and_validate_configuration(self):
        schema = self.app.openapi()['paths']
        for path, method in [('', 'get'), ('/start', 'post'), ('/stop', 'post'), ('/messages', 'get')]:
            self.assertTrue(schema['/api/v1/port-debug' + path][method]['responses']['200']['content']['application/json']['schema'].get('$ref'))
        self.monitor.record(b'hello', ('127.0.0.1', 1000))
        response = await self.client.get('/api/v1/port-debug/messages')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertEqual(response.json()['messages'][0]['content'], 'hello')
        self.assertEqual((await self.client.delete('/api/v1/port-debug/messages')).status_code, 204)
        for changes in [{'port': 80}, {'port': 65536}, {'port': '8082'}, {'host': '192.0.2.1'}, {'protocol': 'shell'}]:
            response = await self.client.post('/api/v1/port-debug/start', json=changes)
            self.assertEqual(response.status_code, 422)

    async def test_non_admin_cannot_read_or_control_receiver(self):
        for role in ['viewer', 'operator']:
            self.user.role = role
            for method, path in [('GET', ''), ('GET', '/messages'), ('POST', '/stop'), ('DELETE', '/messages')]:
                self.assertEqual((await self.client.request(method, '/api/v1/port-debug' + path)).status_code, 403)
            self.assertEqual((await self.client.post('/api/v1/port-debug/start', json={'port': 8082})).status_code, 403)

    async def test_login_required_and_admin_app_token_cannot_access_global_debug(self):
        from app.api.dependencies import current_user
        from app.core.security import create_access_token
        from app.db.session import get_db
        self.app.dependency_overrides.pop(current_user)
        self.assertEqual((await self.client.get('/api/v1/port-debug')).status_code, 401)
        db = MagicMock()
        db.info = {}
        db.get.return_value = SimpleNamespace(id=1, role='admin', enabled=True)
        self.app.dependency_overrides[get_db] = lambda: db
        with patch.dict(os.environ, {'SECRET_KEY': secrets.token_hex(32)}):
            token = create_access_token(1, client_type='app')
            result = await self.client.get('/api/v1/port-debug', headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(result.status_code, 403)
        self.assertEqual(result.json()['error']['code'], 'APP_SCOPE_REQUIRED')
