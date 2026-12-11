"""Live PostgreSQL account flow on a connection-local temporary users table.

Uses the existing User model's DDL, never deletes or changes real users.
Temp table and savepoint fixture disappear when the outer transaction rolls back.
"""
import os
from pathlib import Path
import secrets
import sys
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from fastapi.testclient import TestClient
from sqlalchemy import create_engine,select,text
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.schema import CreateTable
from sqlalchemy.orm import Session
from app.main import app
from app.db.session import get_db
from app.models import User
from app.core.security import verify_password

@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'TEST_DATABASE_URL absent; live account initialization not verified')
class UserLiveTests(unittest.TestCase):
    def setUp(self):
        self.environment=patch.dict(os.environ,{'SECRET_KEY':secrets.token_hex(32)});self.environment.start();self.addCleanup(self.environment.stop)
        engine=create_engine(os.environ['TEST_DATABASE_URL'],hide_parameters=True,connect_args={'connect_timeout':5});self.addCleanup(engine.dispose)
        connection=engine.connect();self.addCleanup(connection.close);transaction=connection.begin();self.addCleanup(transaction.rollback)
        self.connection=connection
        ddl=str(CreateTable(User.__table__).compile(dialect=dialect())).replace('CREATE TABLE users','CREATE TEMPORARY TABLE users',1)
        connection.execute(text(ddl))
        def database():
            with Session(bind=connection,join_transaction_mode='create_savepoint',expire_on_commit=False) as db:
                try:yield db
                except Exception:db.rollback();raise
        overrides=app.dependency_overrides.copy();self.addCleanup(lambda:(app.dependency_overrides.clear(),app.dependency_overrides.update(overrides)))
        app.dependency_overrides[get_db]=database
        self.client=TestClient(app,client=('127.0.0.1',1234),raise_server_exceptions=False);self.addCleanup(self.client.close)
        self.password=secrets.token_urlsafe(8)[:5]
    def proof(self):return {'X-Setup-CSRF':self.client.get('/api/v1/auth/setup').json()['csrf_token'],'Origin':'http://127.0.0.1:5173'}
    def test_real_initialization_hash_unique_login_and_role_permissions(self):
        body={'username':'review-admin','password':self.password,'confirm_password':self.password}
        headers=self.proof()
        proof_cookie=self.client.cookies.get('risk-setup-proof')
        response=self.client.post('/api/v1/auth/setup',headers=headers,json=body)
        self.assertEqual(response.status_code,201)
        digest=self.connection.scalar(select(User.password_hash).where(User.username=='review-admin'));self.assertTrue(verify_password(self.password,digest))
        # Another previously issued proof cannot create a second first admin.
        response=self.client.post('/api/v1/auth/setup',headers={**headers,'Cookie':'risk-setup-proof='+proof_cookie},json={**body,'username':'second-admin'})
        self.assertEqual(response.status_code,409)
        login=self.client.post('/api/v1/auth/login',json={'username':'review-admin','password':self.password});self.assertEqual(login.status_code,200)
        admin={'Authorization':'Bearer '+login.json()['access_token']}
        for role in ['operator','viewer']:
            data={**body,'username':'review-'+role,'role':role}
            response=self.client.post('/api/v1/users',headers=admin,json=data);self.assertEqual(response.status_code,201)
            self.assertEqual(self.client.post('/api/v1/users',headers=admin,json=data).status_code,409)
            login=self.client.post('/api/v1/auth/login',json={'username':data['username'],'password':self.password});self.assertEqual(login.status_code,200)
            role_headers={'Authorization':'Bearer '+login.json()['access_token']}
            self.assertEqual(self.client.get('/api/v1/users',headers=role_headers).status_code,403)
            self.assertEqual(self.client.post('/api/v1/users',headers=role_headers,json={**data,'username':'forbidden-'+role}).status_code,403)
        listing=self.client.get('/api/v1/users',headers=admin);self.assertEqual(len(listing.json()),3);self.assertNotIn('password_hash',listing.text);self.assertNotIn(self.password,listing.text)
        relation=self.connection.scalar(text("SELECT table_schema FROM information_schema.tables WHERE table_name='users' AND table_schema LIKE 'pg_temp_%'"))
        self.assertTrue(relation.startswith('pg_temp_'))
