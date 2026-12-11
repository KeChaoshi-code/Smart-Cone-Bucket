"""In-process ASGI protocol and commit ordering tests; no TCP/database claims."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from app.main import app
from app.api.realtime import get_ws_verifier, Principal
from app.core.security import create_access_token, decode_access_token
from app.realtime.hub import hub
from app.api.routes import ingest_status
from app.schemas.api import StatusReport


class WebsocketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.environment = patch.dict(os.environ, {'SECRET_KEY': secrets.token_hex(32)})
        self.environment.start(); self.addCleanup(self.environment.stop)
        original = app.dependency_overrides.copy()
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(original)))
        app.dependency_overrides[get_ws_verifier] = lambda: lambda token: Principal(decode_access_token(token), time.time() + 60)
        self.incoming = asyncio.Queue(); self.outgoing = asyncio.Queue(); self.task = None
        async def pulse():
            # A bounded timer also makes worker callbacks progress where sandbox
            # restrictions suppress cross-thread event-loop wakeup sockets.
            while True:
                await asyncio.sleep(.01)
        self.pulse = asyncio.create_task(pulse())

    async def asyncTearDown(self):
        if self.task:
            await self.incoming.put({'type': 'websocket.disconnect', 'code': 1000})
            try: await asyncio.wait_for(self.task, 2)
            except (asyncio.TimeoutError, asyncio.CancelledError): pass
        self.pulse.cancel()
        await asyncio.gather(self.pulse, return_exceptions=True)

    async def open(self, origin=None, query=b''):
        scope = {'type': 'websocket', 'asgi': {'version': '3.0'}, 'http_version': '1.1', 'scheme': 'ws', 'path': '/ws/realtime', 'raw_path': b'/ws/realtime', 'query_string': query, 'root_path': '', 'headers': [(b'origin', origin.encode())] if origin else [], 'client': ('127.0.0.1', 1), 'server': ('test', 80), 'subprotocols': []}
        await self.incoming.put({'type': 'websocket.connect'})
        self.task = asyncio.create_task(app(scope, self.incoming.get, self.outgoing.put))
        return await asyncio.wait_for(self.outgoing.get(), 2)

    async def send(self, value):
        await self.incoming.put({'type': 'websocket.receive', 'text': json.dumps(value)})

    async def receive(self):
        value = await asyncio.wait_for(self.outgoing.get(), 2)
        return json.loads(value['text']) if value['type'] == 'websocket.send' else value

    async def test_authenticated_delivery_ping_and_disconnect_cleanup(self):
        self.assertEqual((await self.open())['type'], 'websocket.accept')
        await self.send({'type': 'authenticate', 'token': create_access_token(1)})
        self.assertEqual((await self.receive())['type'], 'ready')
        published = hub.publish('device_status_updated', {'status': {'device_id': 1, 'online_status': 'online'}})
        self.assertEqual(await self.receive(), published)
        await self.send({'type': 'ping'})
        self.assertEqual((await self.receive())['type'], 'pong')
        await self.incoming.put({'type': 'websocket.disconnect', 'code': 1000})
        await asyncio.wait_for(self.task, 2)
        self.task = None
        self.assertEqual(len(hub._clients), 0)

    async def test_invalid_device_and_missing_auth_rejected(self):
        for auth in [{'type': 'authenticate', 'token': 'invalid'}, {'type': 'authenticate', 'token': 'rip_device_fixture'}, {'type': 'ping'}]:
            await self.open(); await self.send(auth)
            self.assertEqual((await self.receive())['code'], 4401)
            await asyncio.wait_for(self.task, 2); self.task = None

    async def test_origin_and_url_tokens_rejected(self):
        for origin, query in [('https://untrusted.invalid', b''), (None, b'token=fixture')]:
            value = await self.open(origin, query)
            self.assertEqual(value['type'], 'websocket.close')
            self.assertIn(value['code'], [4400, 4403])
            await asyncio.wait_for(self.task, 2); self.task = None

    async def test_forwarded_web_origins_on_local_8081_authenticate(self):
        with patch.dict(os.environ):
            os.environ.pop('WS_ALLOWED_ORIGINS', None)
            for origin in ['http://127.0.0.1:8081', 'http://localhost:8081']:
                self.assertEqual((await self.open(origin))['type'], 'websocket.accept')
                await self.send({'type': 'authenticate', 'token': create_access_token(1)})
                self.assertEqual((await self.receive())['type'], 'ready')
                await self.send({'type': 'ping'})
                self.assertEqual((await self.receive())['type'], 'pong')
                await self.incoming.put({'type': 'websocket.disconnect', 'code': 1000})
                await asyncio.wait_for(self.task, 2)
                self.task = None
        self.assertEqual(len(hub._clients), 0)

    async def test_explicit_origin_allowlist_still_overrides_local_defaults(self):
        with patch.dict(os.environ, {'WS_ALLOWED_ORIGINS': 'http://127.0.0.1:8080'}):
            value = await self.open('http://127.0.0.1:8081')
            self.assertEqual(value['type'], 'websocket.close')
            self.assertEqual(value['code'], 4403)
            await asyncio.wait_for(self.task, 2)
            self.task = None

    async def test_token_expiry_closes_connection(self):
        app.dependency_overrides[get_ws_verifier] = lambda: lambda token: Principal(1, time.time() + .1)
        await self.open(); await self.send({'type': 'authenticate', 'token': 'fixture'})
        self.assertEqual((await self.receive())['type'], 'ready')
        self.assertEqual((await self.receive())['code'], 4401)

    async def test_database_auth_failure_is_retryable_and_does_not_mean_bad_login(self):
        from sqlalchemy.exc import OperationalError
        def unavailable(token): raise OperationalError('fixture',{},Exception('fixture unavailable'))
        app.dependency_overrides[get_ws_verifier] = lambda: unavailable
        await self.open();await self.send({'type':'authenticate','token':'fixture'})
        self.assertEqual((await self.receive())['code'],1013)
        await asyncio.wait_for(self.task,2);self.task=None

    async def test_binary_frame_is_rejected_and_connection_is_cleaned(self):
        await self.open();await self.send({'type':'authenticate','token':create_access_token(1)})
        self.assertEqual((await self.receive())['type'],'ready')
        await self.incoming.put({'type':'websocket.receive','bytes':b'fixture'})
        self.assertEqual((await self.receive())['code'],4400)
        await asyncio.wait_for(self.task,2);self.task=None
        self.assertEqual(len(hub._clients),0)

    async def test_database_failure_during_delivery_retries_without_expiring_login(self):
        from sqlalchemy.exc import OperationalError, TimeoutError as DatabaseTimeout
        for failure in [OperationalError('private-query', {}, Exception('private-driver')), DatabaseTimeout('private-pool')]:
            calls = 0
            def verify(token):
                nonlocal calls
                calls += 1
                if calls > 1:
                    raise failure
                return Principal(1, time.time() + 60)
            app.dependency_overrides[get_ws_verifier] = lambda: verify
            await self.open()
            await self.send({'type': 'authenticate', 'token': 'fixture'})
            self.assertEqual((await self.receive())['type'], 'ready')
            hub.publish('event_updated', {'event': {'id': 1}})
            self.assertEqual((await self.receive())['code'], 1013)
            await asyncio.wait_for(self.task, 2)
            self.task = None
            self.assertEqual(len(hub._clients), 0)

    async def test_slow_client_queue_closes_once_and_discards_later_messages(self):
        client=hub.register(time.time()+60)
        try:
            for index in range(130): hub.enqueue(client, {'index':index})
            self.assertTrue(client.closing)
            self.assertIsNone(client.queue.get_nowait())
            self.assertTrue(client.queue.empty())
        finally: hub.unregister(client)


class CommitOrderingTests(unittest.TestCase):
    def test_failed_commit_never_publishes(self):
        db = SimpleNamespace(flush=lambda: None,commit=lambda: (_ for _ in ()).throw(RuntimeError('fixture commit failure')))
        with patch('app.services.devices.status_row', return_value=SimpleNamespace()), patch('app.api.routes.hub.publish') as publish:
            with self.assertRaises(RuntimeError):
                ingest_status(StatusReport(battery=80), SimpleNamespace(id=1), db)
            publish.assert_not_called()

    def test_publish_occurs_after_commit_and_refresh(self):
        order = []
        db = SimpleNamespace(flush=lambda: None,commit=lambda: order.append('commit'), refresh=lambda status: order.append('refresh'))
        with patch('app.services.devices.status_row', return_value=SimpleNamespace()), patch('app.api.routes.public_status', return_value={'device_id': 1}), patch('app.api.routes.public_device', return_value={'id': 1}), patch('app.api.routes.hub.publish', side_effect=lambda *args: order.append('publish')):
            ingest_status(StatusReport(battery=80), SimpleNamespace(id=1), db)
        self.assertEqual(order, ['commit', 'refresh', 'publish'])
