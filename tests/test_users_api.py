"""Account HTTP contracts with an in-memory session double; no database claims."""
import asyncio
from datetime import datetime,timezone
import os
from pathlib import Path
import secrets
import sys
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
import httpx
from app.main import app
from app.db.session import get_db
from app.models import User, DeviceBinding
from app.core.security import create_access_token,hash_password,verify_password

class MemoryDB:
    def __init__(self):self.users=[];self.pending=[];self.lock_calls=0;self.commits=0;self.info={}
    def scalar(self,query):
        if query.column_descriptions[0].get('entity') is DeviceBinding:return None
        username=query.compile().params.get('username_1')
        found=next((user for user in self.users if username is None or user.username==username),None)
        if found is None:return None
        return found if query.column_descriptions[0]['expr'] is User else found.id
    def scalars(self,query):return reversed(self.users)
    def get(self,model,subject):return next((user for user in self.users if user.id==subject),None)
    def execute(self,query,params):self.lock_calls+=1
    def add(self,user):
        if isinstance(user,User):self.pending.append(user)
    def flush(self):
        for index,user in enumerate(self.pending,1):
            if user.id is None:user.id=len(self.users)+index
    def commit(self):
        for user in self.pending:
            user.id=len(self.users)+1;user.created_at=datetime.now(timezone.utc);self.users.append(user)
        self.pending=[];self.commits+=1
    def refresh(self,user):pass

class UserAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Password fixture hashing is intentionally synchronous; give it a
        # realistic slow-callback threshold without changing product behavior.
        asyncio.get_running_loop().slow_callback_duration=1.0
        self.env=patch.dict(os.environ,{'SECRET_KEY':secrets.token_hex(32)});self.env.start();self.addCleanup(self.env.stop)
        overrides=app.dependency_overrides.copy();self.addCleanup(lambda:(app.dependency_overrides.clear(),app.dependency_overrides.update(overrides)))
        self.db=MemoryDB();app.dependency_overrides[get_db]=lambda:self.db
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=('127.0.0.1',1234),raise_app_exceptions=False),base_url='http://127.0.0.1')
        async def pulse():
            while True:await asyncio.sleep(.01)
        self.pulse=asyncio.create_task(pulse())
        self.password=secrets.token_urlsafe(8)[:5]
    async def asyncTearDown(self):
        await self.client.aclose();self.pulse.cancel();await asyncio.gather(self.pulse,return_exceptions=True)
    def body(self,username='管理员'):
        return {'username':username,'password':self.password,'confirm_password':self.password}
    async def proof(self):
        result=await self.client.get('/api/v1/auth/setup');self.assertEqual(result.status_code,200)
        return {'X-Setup-CSRF':result.json()['csrf_token'],'Origin':'http://127.0.0.1:5173'}
    def role_user(self,role):
        user=User(id=len(self.db.users)+1,username=role,role=role,enabled=True,created_at=datetime.now(timezone.utc),password_hash=hash_password(self.password));self.db.users.append(user)
        return {'Authorization':'Bearer '+create_access_token(user.id)}
    async def test_first_admin_five_character_password_and_automatic_login_contract(self):
        headers=await self.proof()
        created=await self.client.post('/api/v1/auth/setup',headers=headers,json=self.body())
        self.assertEqual(created.status_code,201);self.assertEqual(created.json()['role'],'admin')
        self.assertNotIn('password_hash',created.json());self.assertNotIn(self.password,created.text)
        self.assertTrue(verify_password(self.password,self.db.users[0].password_hash));self.assertEqual(self.db.lock_calls,1)
        result=await self.client.post('/api/v1/auth/login',json={'username':'管理员','password':self.password})
        self.assertEqual(result.status_code,200);self.assertEqual(result.json()['user']['role'],'admin')
        status=await self.client.get('/api/v1/auth/setup');self.assertFalse(status.json()['initialization_required']);self.assertNotIn('csrf_token',status.json())
    async def test_four_characters_confirmation_and_privilege_injection_are_rejected_without_echo(self):
        headers=await self.proof()
        for change in [{'password':self.password[:4],'confirm_password':self.password[:4]},{'confirm_password':'different'},{'role':'admin'}]:
            response=await self.client.post('/api/v1/auth/setup',headers=headers,json={**self.body(),**change})
            self.assertEqual(response.status_code,422);self.assertNotIn(self.password,response.text)
        self.assertEqual(self.db.commits,0)
    async def test_missing_forged_expired_and_cross_origin_setup_proofs_are_rejected(self):
        response=await self.client.post('/api/v1/auth/setup',json=self.body());self.assertEqual(response.status_code,403)
        headers=await self.proof()
        for change in [{'X-Setup-CSRF':'forged'},{'Origin':'https://attacker.invalid'}]:
            response=await self.client.post('/api/v1/auth/setup',headers={**headers,**change},json=self.body());self.assertEqual(response.status_code,403)
        with patch('app.api.users.time.time',return_value=0):expired=await self.proof()
        response=await self.client.post('/api/v1/auth/setup',headers=expired,json=self.body());self.assertEqual(response.status_code,403)
        self.assertEqual(self.db.commits,0)
    async def test_existing_disabled_or_viewer_accounts_keep_initialization_closed(self):
        headers=await self.proof();self.role_user('viewer');self.db.users[0].enabled=False
        response=await self.client.post('/api/v1/auth/setup',headers=headers,json=self.body());self.assertEqual(response.status_code,409)
        self.assertFalse((await self.client.get('/api/v1/auth/setup')).json()['initialization_required']);self.assertEqual(self.db.commits,0)
    async def test_proxy_remote_address_disables_initialization(self):
        response=await self.client.get('/api/v1/auth/setup',headers={'X-Real-IP':'203.0.113.4'})
        self.assertTrue(response.json()['initialization_required']);self.assertFalse(response.json()['setup_available']);self.assertNotIn('csrf_token',response.json())
    async def test_only_admin_can_list_or_create_users_and_passwords_stay_private(self):
        self.assertEqual((await self.client.get('/api/v1/users')).status_code,401)
        for role in ['viewer','operator']:
            headers=self.role_user(role)
            self.assertEqual((await self.client.get('/api/v1/users',headers=headers)).status_code,403)
            self.assertEqual((await self.client.post('/api/v1/users',headers=headers,json={**self.body('新用户'),'role':'admin'})).status_code,403)
        admin=self.role_user('admin')
        result=await self.client.post('/api/v1/users',headers=admin,json={**self.body('新用户'),'role':'operator'})
        self.assertEqual(result.status_code,201);self.assertEqual(result.json()['role'],'operator');self.assertNotIn(self.password,result.text)
        duplicate=await self.client.post('/api/v1/users',headers=admin,json={**self.body('新用户'),'role':'viewer'})
        self.assertEqual(duplicate.status_code,409)
        listing=await self.client.get('/api/v1/users',headers=admin)
        self.assertEqual(listing.status_code,200);self.assertNotIn('password_hash',listing.text);self.assertNotIn(self.password,listing.text)
