"""Real ASGI binding contracts with explicit persistence doubles, no TCP/PG claims."""
import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import secrets
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import httpx

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from fastapi.security import HTTPAuthorizationCredentials
from app.main import app
from app.api.dependencies import current_user, ingest_device
from app.api.realtime import Principal, get_ws_verifier
from app.core.security import create_access_token, hash_password
from app.db.session import get_db
from app.models import Device, DeviceBinding, User
from app.realtime.hub import hub
import test_realtime as realtime_fixtures


class BindingHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration=1.0
        self.environment=patch.dict(os.environ,{'SECRET_KEY':secrets.token_hex(32)})
        self.environment.start();self.addCleanup(self.environment.stop)
        overrides=app.dependency_overrides.copy()
        self.addCleanup(lambda:(app.dependency_overrides.clear(),app.dependency_overrides.update(overrides)))
        self.password=secrets.token_urlsafe(16)
        self.user=User(id=15,username='app-user',password_hash=hash_password(self.password),role='operator',enabled=True)
        now=datetime.now(timezone.utc)
        self.device=Device(id=3,device_code='EIE-001',device_type='triangle',name='App test',enabled=True,created_at=now,updated_at=now)
        self.binding=DeviceBinding(id=8,user_id=15,device_id=3,binding_status='active',created_at=now,updated_at=now)
        self.db=MagicMock();self.db.scalar.return_value=self.user
        app.dependency_overrides[get_db]=lambda:self.db
        app.dependency_overrides[ingest_device]=lambda:self.device
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=False),base_url='http://test')
        async def pulse():
            while True:await asyncio.sleep(.01)
        self.pulse=asyncio.create_task(pulse())

    async def asyncTearDown(self):
        await self.client.aclose();self.pulse.cancel();await asyncio.gather(self.pulse,return_exceptions=True)

    def packet(self,**changes):
        return {'username':'app-user','password':self.password,'device_code':'EIE-001','binding_code':'048271',**changes}

    async def test_token_expiring_during_user_lookup_returns_401_instead_of_500(self):
        import jwt
        from app.core.security import access_token_claims
        looked_up = False
        def lookup(model, identifier):
            nonlocal looked_up
            looked_up = True
            return self.user
        def claims(token):
            if looked_up:
                raise jwt.ExpiredSignatureError('private-expiry-fixture')
            return access_token_claims(token)
        self.db.get.side_effect = lookup
        token = create_access_token(self.user.id)
        with patch('app.api.dependencies.access_token_claims', side_effect=claims):
            response = await self.client.get('/api/v1/devices', headers={'Authorization': 'Bearer ' + token})
        self.db.get.assert_called_once_with(User, self.user.id)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error']['code'], 'INVALID_TOKEN')
        self.assertEqual(response.headers['www-authenticate'], 'Bearer')
        self.assertNotIn('private-expiry-fixture', response.text)

    async def test_bind_uses_shared_real_password_verification_and_returns_scoped_existing_jwt(self):
        from app.core.security import access_token_claims
        with patch('app.api.bindings.bind_device',return_value=(self.binding,self.device)) as bind,patch.object(hub,'close_user') as close:
            response=await self.client.post('/api/v1/device-bindings/bind',json=self.packet())
        self.assertEqual(response.status_code,201);self.assertEqual(response.headers['cache-control'],'no-store')
        self.assertEqual(response.json()['device']['id'],3);self.assertEqual(response.json()['user']['id'],15)
        self.assertEqual(access_token_claims(response.json()['access_token'])['client_type'],'app')
        self.assertEqual(bind.call_args.args[1].id,15);close.assert_called_once_with(15)
        self.assertNotIn(self.password,response.text);self.assertNotIn('048271',response.text)

    async def test_bad_password_and_unknown_username_use_existing_generic_error_and_never_bind(self):
        for known in [True,False]:
            self.db.scalar.return_value=self.user if known else None
            with patch('app.api.bindings.bind_device') as bind:
                response=await self.client.post('/api/v1/device-bindings/bind',json=self.packet(password='wrong-secret'))
            self.assertEqual(response.status_code,401);self.assertEqual(response.json()['error']['code'],'INVALID_CREDENTIALS')
            bind.assert_not_called();self.assertNotIn('wrong-secret',response.text)

    async def test_request_validation_and_path_body_mismatch_never_echo_secrets(self):
        response=await self.client.post('/api/v1/device-bindings/bind',json=self.packet(user_id=99))
        self.assertEqual(response.status_code,422)
        self.assertNotIn(self.password,response.text);self.assertNotIn('048271',response.text)
        for code,kind in [('EIE-002','triangle'),('EIE-001','master_cone')]:
            response=await self.client.post('/api/v1/device-ingest/EIE-001/identify',json={
                'device_code':code,'device_type':kind,'binding_code':'048271'})
            self.assertEqual(response.status_code,409);self.assertNotIn('048271',response.text)
        self.db.commit.assert_not_called()

    async def test_failed_binding_commit_does_not_invalidate_or_announce_a_success(self):
        with patch('app.api.bindings.bind_device',side_effect=RuntimeError('private-fixture')),patch.object(hub,'close_user') as close:
            response=await self.client.post('/api/v1/device-bindings/bind',json=self.packet())
        self.assertEqual(response.status_code,500);self.assertNotIn('private-fixture',response.text)
        close.assert_not_called()

    async def test_current_user_cannot_escape_binding_history_with_web_token_but_admin_web_is_preserved(self):
        self.db.info={};self.db.get.return_value=self.user;self.db.scalar.return_value=8
        token=HTTPAuthorizationCredentials(scheme='Bearer',credentials=create_access_token(15))
        current_user(15,self.db,credentials=token)
        self.assertEqual(self.db.info['app_user_id'],15)
        query=self.db.scalar.call_args.args[0]
        self.assertNotIn('binding_status',str(query.whereclause))
        self.user.role='admin'
        current_user(15,self.db,credentials=token)
        self.assertIsNone(self.db.info['app_user_id'])
        token=HTTPAuthorizationCredentials(scheme='Bearer',credentials=create_access_token(15,client_type='app'))
        current_user(15,self.db,credentials=token)
        self.assertEqual(self.db.info['app_user_id'],15)


class DirectedWebsocketTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=realtime_fixtures.WebsocketTests.asyncSetUp
    asyncTearDown=realtime_fixtures.WebsocketTests.asyncTearDown
    open=realtime_fixtures.WebsocketTests.open
    send=realtime_fixtures.WebsocketTests.send
    receive=realtime_fixtures.WebsocketTests.receive

    async def test_authenticated_app_gets_only_its_directed_device_messages(self):
        app.dependency_overrides[get_ws_verifier]=lambda:lambda token:Principal(15,time.time()+60,False,8)
        await self.open();await self.send({'type':'authenticate','token':create_access_token(15,client_type='app')})
        ready=await self.receive();self.assertEqual(ready['data']['scope'],'user');self.assertEqual(ready['sequence'],0)
        hub.publish('device_status_updated',{'status':{'device_id':99}})
        hub.publish_to_user(16,'device_status_updated',{'status':{'device_id':4}},binding_id=9)
        await self.send({'type':'ping'});self.assertEqual((await self.receive())['type'],'pong')
        hub.publish_to_user(15,'device_status_updated',{'status':{'device_id':3}},binding_id=8)
        message=await self.receive()
        self.assertEqual(message['data']['status']['device_id'],3);self.assertEqual(message['sequence'],1)

    async def test_binding_change_is_rechecked_before_sending_an_already_queued_message(self):
        current=[8]
        app.dependency_overrides[get_ws_verifier]=lambda:lambda token:Principal(15,time.time()+60,False,current[0])
        await self.open();await self.send({'type':'authenticate','token':create_access_token(15,client_type='app')})
        self.assertEqual((await self.receive())['type'],'ready')
        current[0]=None
        hub.publish_to_user(15,'device_status_updated',{'status':{'device_id':3}},binding_id=8)
        self.assertEqual((await self.receive())['code'],1013)

    async def test_global_admin_connection_keeps_existing_stream_and_broadcast(self):
        app.dependency_overrides[get_ws_verifier]=lambda:lambda token:Principal(1,time.time()+60,True,None)
        await self.open();await self.send({'type':'authenticate','token':create_access_token(1)})
        self.assertEqual((await self.receive())['data']['scope'],'global')
        expected=hub.publish('device_position_updated',{'device':{'id':3}})
        self.assertEqual(await self.receive(),expected)

    async def test_prebinding_global_connection_cannot_continue_receiving_after_user_becomes_scoped(self):
        restricted=[False]
        app.dependency_overrides[get_ws_verifier]=lambda:lambda token:Principal(15,time.time()+60,not restricted[0],8 if restricted[0] else None)
        await self.open();await self.send({'type':'authenticate','token':create_access_token(15)})
        self.assertEqual((await self.receive())['data']['scope'],'global')
        restricted[0]=True
        hub.publish('device_status_updated',{'status':{'device_id':99}})
        self.assertEqual((await self.receive())['code'],1013)
