"""Binding rules, JWT separation and directed queues; no live database claims."""
import asyncio
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import secrets
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex
from app.core.errors import APIError
from app.core.security import access_token_claims, create_access_token, hash_password, verify_password
from app.models import Device, DeviceBinding, User
from app.realtime.hub import RealtimeHub
from app.schemas.api import DeviceCreate, PositionReport, StatusReport
from app.schemas.bindings import BindDevice, DeviceIdentification, RegisteredDeviceCreate
from app.services.bindings import bind_device, binding_attempt, identify_device, unbind_device


class BindingRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code = '048271'
        cls.digest = hash_password(cls.code)

    def device(self, **extra):
        return SimpleNamespace(id=3, device_code='EIE-001', device_type='triangle', enabled=True,
                               binding_code_hash=self.digest, **extra)

    def body(self, **extra):
        return BindDevice(**{'username':'operator','password':'fixture-password',
                            'device_code':'EIE-001','binding_code':self.code, **extra})

    def assert_error(self, code, action):
        with self.assertRaises(APIError) as caught:
            action()
        self.assertEqual(caught.exception.code, code)

    def test_eie_codes_and_six_digit_codes_are_strict_but_legacy_device_creation_remains(self):
        for code in ['EIE-001', 'EIE-002', 'EIE-999']:
            self.assertEqual(RegisteredDeviceCreate(device_code=code,name='test',device_type='triangle').device_code,code)
        for code in ['EIE-1','EIE-1234','eie-001','EIE-ABC','Triangle-Legacy','EIE-001\n']:
            with self.subTest(code=code),self.assertRaises(ValidationError):
                RegisteredDeviceCreate(device_code=code,name='test',device_type='triangle')
        for code in ['EIE-1','eie-001','EIE-ABC']:
            with self.assertRaises(ValidationError):DeviceCreate(device_code=code,name='test',device_type='triangle')
        self.assertEqual(DeviceCreate(device_code='Triangle-Legacy',name='legacy',device_type='triangle').device_code,'Triangle-Legacy')
        for code in [123456,'12345','1234567','secret']:
            with self.assertRaises(ValidationError):self.body(binding_code=code)
        with self.assertRaises(ValidationError):BindDevice(**self.body().model_dump(), user_id=99)

    def test_identity_hashes_secret_without_rewriting_identity_and_rejects_path_or_type_mismatch(self):
        device = self.device()
        device.binding_code_hash = None
        payload = DeviceIdentification(device_code='EIE-001',device_type='triangle',binding_code=self.code)
        identify_device(device,payload)
        self.assertNotEqual(device.binding_code_hash,self.code)
        self.assertTrue(verify_password(self.code,device.binding_code_hash))
        previous=device.binding_code_hash
        identify_device(device,payload)
        self.assertEqual(device.binding_code_hash,previous)
        self.assert_error('DEVICE_IDENTITY_MISMATCH',lambda:identify_device(device,payload.model_copy(update={'device_code':'EIE-002'})))
        self.assert_error('DEVICE_TYPE_MISMATCH',lambda:identify_device(device,payload.model_copy(update={'device_type':'master_cone'})))
        self.assertEqual((device.device_code,device.device_type),('EIE-001','triangle'))

    def test_identity_reports_cannot_inject_user_or_token_and_secrets_are_not_in_repr(self):
        packet={'device_code':'EIE-001','device_type':'triangle','binding_code':self.code,'battery':85}
        report=StatusReport(**packet)
        self.assertNotIn(self.code,repr(report))
        self.assertNotIn('fixture-password',repr(self.body()))
        for extra in [{'user_id':9},{'device_token':'rip_device_fixture'},{'binding_code':None}]:
            with self.assertRaises(ValidationError):StatusReport(**{**packet,**extra})
        with self.assertRaises(ValidationError):StatusReport(binding_code=self.code,battery=80)
        point=PositionReport(**packet_without_battery(packet),longitude=116.4,latitude=39.9,recorded_at=datetime.now(timezone.utc))
        self.assertEqual(point.device_code,'EIE-001')

    def test_bind_succeeds_for_triangle_and_master_with_no_password_persistence(self):
        for kind in ['triangle','master_cone']:
            db=MagicMock();device=self.device();device.device_type=kind
            db.scalar.side_effect=[User(id=15),device,None,None]
            binding,result=bind_device(db,SimpleNamespace(id=15),self.body())
            self.assertEqual((binding.user_id,binding.device_id,binding.binding_status),(15,3,'active'))
            self.assertIs(result,device)
            self.assertFalse(hasattr(binding,'password'));self.assertFalse(hasattr(binding,'binding_code'))
            db.commit.assert_called_once()

    def test_binding_errors_reject_missing_slave_disabled_wrong_secret_and_exclusive_ownership(self):
        cases=[(None,None,None,'DEVICE_NOT_FOUND'),
               ('slave_cone',None,None,'DEVICE_TYPE_MISMATCH'),
               ('disabled',None,None,'DEVICE_DISABLED'),
               ('bad-code',None,None,'INVALID_BINDING_CODE'),
               ('triangle',7,None,'USER_ALREADY_BOUND'),
               ('triangle',None,8,'DEVICE_ALREADY_BOUND')]
        for index,(kind,user_binding,device_binding,expected) in enumerate(cases):
            device=self.device() if kind else None
            if kind=='slave_cone':device.device_type=kind
            if kind=='disabled':device.enabled=False
            if kind=='bad-code':device.binding_code_hash=None
            db=MagicMock();db.scalar.side_effect=[User(id=100+index),device,user_binding,device_binding]
            self.assert_error(expected,lambda:bind_device(db,SimpleNamespace(id=100+index),self.body()))
            db.commit.assert_not_called()

    def test_binding_attempts_are_bounded_without_storing_plaintext_secrets(self):
        identifier=secrets.randbelow(10**9)
        for _ in range(10):binding_attempt(identifier,'EIE-009',now=10)
        self.assert_error('BINDING_RATE_LIMITED',lambda:binding_attempt(identifier,'EIE-009',now=11))
        binding_attempt(identifier,'EIE-009',now=311)

    def test_only_owner_or_admin_can_soft_unbind(self):
        row=DeviceBinding(id=5,user_id=15,device_id=3,binding_status='active')
        db=MagicMock();db.get.return_value=row
        self.assert_error('FORBIDDEN',lambda:unbind_device(db,5,SimpleNamespace(id=16,role='operator')))
        db.commit.assert_not_called()
        db.scalar.side_effect=[User(id=15),Device(id=3),row]
        self.assertEqual(unbind_device(db,5,SimpleNamespace(id=15,role='viewer')).binding_status,'inactive')
        db.delete.assert_not_called();db.commit.assert_called_once()

    def test_binding_indexes_enforce_both_active_keys_and_migration_is_reversible(self):
        indexes={index.name:str(CreateIndex(index).compile(dialect=postgresql.dialect())) for index in DeviceBinding.__table__.indexes}
        for name,column in [('uq_device_bindings_active_user','user_id'),('uq_device_bindings_active_device','device_id')]:
            self.assertIn('CREATE UNIQUE INDEX',indexes[name]);self.assertIn(f'({column})',indexes[name]);self.assertIn("WHERE binding_status = 'active'",indexes[name])
        config=Config(str(Path(__file__).resolve().parents[1]/'backend/alembic.ini'))
        with patch.dict(os.environ,{'DATABASE_URL':'postgresql+psycopg://localhost/fixture_offline'}):
            output=io.StringIO();config.output_buffer=output
            command.upgrade(config,'0006_history_alarms:0007_device_bindings',sql=True)
            self.assertIn('ADD COLUMN binding_code_hash',output.getvalue())
            self.assertIn('CREATE TABLE device_bindings',output.getvalue())
            output=io.StringIO();config.output_buffer=output
            command.downgrade(config,'0007_device_bindings:0006_history_alarms',sql=True)
            self.assertIn('DROP TABLE device_bindings',output.getvalue())
            self.assertIn('DROP COLUMN binding_code_hash',output.getvalue())

    def test_app_tokens_use_the_existing_signature_validation_and_web_users_remain_compatible(self):
        with patch.dict(os.environ,{'SECRET_KEY':secrets.token_hex(32)}):
            self.assertEqual(access_token_claims(create_access_token(15,client_type='app'))['client_type'],'app')
            self.assertEqual(access_token_claims(create_access_token(15))['client_type'],'web')
        from app.services.audit import safe
        self.assertEqual(safe({'binding_code':self.code,'binding_code_hash':self.digest,'safe':'ok'}),{'safe':'ok'})
        self.assertNotIn(self.code,safe('binding_code='+self.code))


def packet_without_battery(packet):
    return {k:v for k,v in packet.items() if k!='battery'}


class DirectedHubTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_messages_reach_only_the_correct_binding_and_global_web_stays_live(self):
        hub=RealtimeHub()
        admin=hub.register(time.time()+60,user_id=1)
        first=hub.register(time.time()+60,user_id=15,global_access=False,binding_id=10)
        second=hub.register(time.time()+60,user_id=16,global_access=False,binding_id=11)
        hub.publish('device_status_updated',{'status':{'device_id':3}})
        hub.publish_to_user(15,'device_status_updated',{'status':{'device_id':3}},binding_id=10)
        await asyncio.sleep(0)
        self.assertEqual(admin.queue.qsize(),1);self.assertEqual(first.queue.qsize(),1);self.assertTrue(second.queue.empty())
        self.assertEqual(first.queue.get_nowait()['sequence'],1)
        hub.publish('unrelated',{})
        hub.publish_to_user(15,'device_position_updated',{},binding_id=10)
        await asyncio.sleep(0)
        self.assertEqual(first.queue.get_nowait()['sequence'],2)
        self.assertTrue(second.queue.empty())

    async def test_unbind_discards_queued_private_data_and_new_connections_cannot_receive_old_binding_messages(self):
        hub=RealtimeHub()
        old=hub.register(time.time()+60,user_id=15,global_access=False,binding_id=10)
        hub.publish_to_user(15,'device_status_updated',{},binding_id=10)
        hub.close_user(15)
        await asyncio.sleep(0)
        self.assertIsNone(old.queue.get_nowait());self.assertTrue(old.queue.empty())
        new=hub.register(time.time()+60,user_id=15,global_access=False,binding_id=12)
        hub.publish_to_user(15,'device_status_updated',{},binding_id=10)
        await asyncio.sleep(0)
        self.assertTrue(new.queue.empty());self.assertTrue(old.queue.empty())

    async def test_one_user_can_have_multiple_connections_without_leaking_global_sequence_gaps(self):
        hub=RealtimeHub()
        clients=[hub.register(time.time()+60,user_id=15,global_access=False,binding_id=10) for _ in range(2)]
        for _ in range(5):hub.publish('other-device',{})
        hub.publish_to_user(15,'triangle_task_updated',{},binding_id=10)
        await asyncio.sleep(0)
        for client in clients:
            message=client.queue.get_nowait()
            self.assertEqual(message['sequence'],1);self.assertEqual(message['stream_id'],client.stream_id)
