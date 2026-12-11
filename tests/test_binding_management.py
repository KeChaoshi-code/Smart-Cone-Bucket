"""Admin binding UI contracts and atomic replacement; no database claims here."""
from datetime import datetime, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from pydantic import ValidationError
from app.api.dependencies import current_user
from app.core.errors import APIError
from app.core.security import create_access_token
from app.main import app
from app.models import Device, DeviceBinding, User
from app.realtime.hub import hub
from app.schemas.bindings import AdminBindingChange
from app.services.bindings import assign_binding, list_bindings
import test_device_bindings_api as fixtures


class AdminBindingRuleTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.users = [User(id=15, username='first', enabled=True), User(id=16, username='second', enabled=True)]
        self.devices = [Device(id=3, device_code='EIE-001', device_type='triangle', enabled=True),
                        Device(id=4, device_code='Legacy-master', device_type='master_cone', enabled=True)]
        self.old = [DeviceBinding(id=8, user_id=15, device_id=3, binding_status='active'),
                    DeviceBinding(id=9, user_id=16, device_id=4, binding_status='active')]
        self.admin = SimpleNamespace(id=1)
        self.db = MagicMock(); self.db.info = {}
        self.db.scalars.side_effect = [self.users, self.devices]
        self.db.scalar.side_effect = [*self.old, *self.old]
        def persist(row):
            if isinstance(row, DeviceBinding):
                row.id = 10; row.created_at = self.now; row.updated_at = self.now
        self.db.add.side_effect = persist

    def data(self, **changes):
        return AdminBindingChange(**{'user_id':15, 'device_id':4, 'expected_user_binding_id':8,
                                     'expected_device_binding_id':9, **changes})

    def test_both_preconditions_are_required_and_identifiers_are_strict(self):
        for field in self.data().model_dump():
            body = self.data().model_dump(); body.pop(field)
            with self.assertRaises(ValidationError): AdminBindingChange(**body)
        for field in ['user_id', 'device_id', 'expected_user_binding_id', 'expected_device_binding_id']:
            for value in [0, -1, True, '15', 1.5, 9223372036854775808]:
                with self.assertRaises(ValidationError): self.data(**{field:value})
        self.data(expected_user_binding_id=None, expected_device_binding_id=None)
        with self.assertRaises(ValidationError): self.data(password='never-accepted')

    def test_reassignment_deactivates_both_before_insert_and_commits_one_transaction(self):
        steps = []
        self.db.flush.side_effect = lambda: steps.append([row.binding_status for row in self.old])
        binding, user, device, affected = assign_binding(self.db, self.data(), self.admin)
        self.assertEqual((binding.user_id, binding.device_id), (15,4))
        self.assertEqual(steps, [['inactive','inactive'], ['inactive','inactive']])
        self.assertEqual(affected, {15,16}); self.assertEqual((user.id,device.id), (15,4))
        self.db.commit.assert_called_once(); self.db.delete.assert_not_called()
        logs = [call.args[0] for call in self.db.add.call_args_list if not isinstance(call.args[0],DeviceBinding)]
        self.assertEqual([row.action for row in logs], ['unbound','unbound','binding_assigned'])
        self.assertEqual(logs[-1].details['replaced_binding_ids'],[8,9])
        self.assertTrue(all(row.actor_id==1 for row in logs))
        for call in self.db.scalars.call_args_list:
            sql = str(call.args[0]); self.assertIn('ORDER BY',sql); self.assertIn('FOR UPDATE',sql)

    def test_reassignment_rechecks_both_sides_after_locks_and_rejects_stale_snapshot(self):
        for key in ['expected_user_binding_id', 'expected_device_binding_id']:
            self.db.scalar.side_effect = [*self.old, *self.old]
            self.db.scalars.side_effect = [self.users,self.devices]
            with self.assertRaises(APIError) as caught: assign_binding(self.db,self.data(**{key:None}),self.admin)
            self.assertEqual(caught.exception.code,'STALE_BINDING')
        self.assertEqual([row.binding_status for row in self.old],['active','active'])
        self.db.flush.assert_not_called(); self.db.commit.assert_not_called()

    def test_identical_pair_is_idempotent_without_log_write_commit_or_socket_reset(self):
        self.db.scalar.side_effect = [self.old[0]] * 4
        result = assign_binding(self.db,self.data(device_id=3,expected_device_binding_id=8),self.admin)
        self.assertIs(result[0],self.old[0]); self.assertEqual(result[-1],set())
        self.db.commit.assert_not_called(); self.db.add.assert_not_called()

    def test_first_admin_assignment_needs_no_user_password_or_device_binding_code(self):
        self.db.scalar.side_effect=[None]*4
        self.devices[1].binding_code_hash=None
        result=assign_binding(self.db,self.data(expected_user_binding_id=None,expected_device_binding_id=None),self.admin)
        self.assertEqual((result[0].user_id,result[0].device_id),(15,4));self.assertEqual(result[-1],{15})
        self.db.commit.assert_called_once()
        self.assertIsNone(self.devices[1].binding_code_hash)

    def test_missing_disabled_and_slave_targets_preserve_existing_relationships(self):
        cases = [('user_missing','USER_NOT_FOUND'),('user_disabled','USER_DISABLED'),
                 ('device_missing','DEVICE_NOT_FOUND'),('device_disabled','DEVICE_DISABLED'),('slave','DEVICE_TYPE_MISMATCH')]
        for kind,code in cases:
            with self.subTest(kind=kind):
                users = list(self.users); devices = list(self.devices)
                if kind=='user_missing': users=[]
                if kind=='device_missing': devices=[]
                self.users[0].enabled=kind!='user_disabled'
                self.devices[1].enabled=kind!='device_disabled'
                self.devices[1].device_type='slave_cone' if kind=='slave' else 'master_cone'
                self.db.scalar.side_effect=[*self.old]; self.db.scalars.side_effect=[users,devices]
                with self.assertRaises(APIError) as caught: assign_binding(self.db,self.data(),self.admin)
                self.assertEqual(caught.exception.code,code)
                self.assertTrue(all(row.binding_status=='active' for row in self.old))
        self.db.commit.assert_not_called(); self.db.flush.assert_not_called()

    def test_admin_list_joins_in_one_page_query_and_never_serializes_secrets(self):
        row = self.old[0]; row.created_at=row.updated_at=self.now
        self.users[0].password_hash='private-password-hash'; self.devices[0].binding_code_hash='private-code-hash'
        self.db.execute.return_value=[(row,self.users[0],self.devices[0])]
        result=list_bindings(self.db,20,40,'active')
        self.assertEqual(result[0]['binding_id'],8); self.assertNotIn('hash',repr(result))
        self.db.execute.assert_called_once()
        query=self.db.execute.call_args.args[0]
        self.assertEqual(query.compile().params['param_1'],20)
        self.assertIn('JOIN users',str(query)); self.assertIn('JOIN devices',str(query))


class AdminBindingHTTPTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.BindingHTTPTests.asyncSetUp
    asyncTearDown = fixtures.BindingHTTPTests.asyncTearDown

    def body(self):
        return {'user_id':15,'device_id':3,'expected_user_binding_id':None,'expected_device_binding_id':None}

    async def test_admin_lists_and_assigns_only_public_binding_fields_and_closes_after_commit(self):
        self.user.role='admin'; app.dependency_overrides[current_user]=lambda:self.user
        steps=[]
        def assign(*args):
            self.db.commit(); steps.append('commit'); return self.binding,self.user,self.device,{15,16}
        with patch('app.api.bindings.assign_binding',side_effect=assign), patch.object(hub,'close_user',side_effect=lambda uid:steps.append(uid)):
            response=await self.client.put('/api/v1/device-bindings',json=self.body())
        self.assertEqual(response.status_code,200); self.assertEqual(steps[0],'commit'); self.assertEqual(set(steps[1:]),{15,16})
        self.assertEqual(response.json()['binding_id'],8); self.assertNotIn('hash',response.text)
        self.assertEqual(response.headers['cache-control'],'no-store')
        with patch('app.api.bindings.list_bindings',return_value=[response.json()]) as listing:
            response=await self.client.get('/api/v1/device-bindings?limit=20&offset=40&binding_status=inactive')
        self.assertEqual(response.status_code,200); self.assertEqual(listing.call_args.args[1:],(20,40,'inactive'))
        self.assertEqual(response.headers['cache-control'],'no-store')

    async def test_failed_assignment_never_closes_connections_or_reports_success(self):
        self.user.role='admin'; app.dependency_overrides[current_user]=lambda:self.user
        with patch('app.api.bindings.assign_binding',side_effect=RuntimeError('private-database-error')),patch.object(hub,'close_user') as close:
            response=await self.client.put('/api/v1/device-bindings',json=self.body())
        self.assertEqual(response.status_code,500); close.assert_not_called(); self.assertNotIn('private-database-error',response.text)

    async def test_anonymous_nonadmin_device_and_admin_app_tokens_cannot_manage_bindings(self):
        self.db.info={}; self.db.get.return_value=self.user; self.db.scalar.return_value=None
        for role,client_type in [('operator','web'),('viewer','web'),('admin','app')]:
            self.user.role=role
            headers={'Authorization':'Bearer '+create_access_token(self.user.id,client_type=client_type)}
            for method in ['get','put']:
                response=await getattr(self.client,method)('/api/v1/device-bindings',headers=headers,**({'json':self.body()} if method=='put' else {}))
                self.assertEqual(response.status_code,403,(role,client_type,method))
        for headers in [{},{'Authorization':'Bearer rip_device_fixture'}]:
            response=await self.client.get('/api/v1/device-bindings',headers=headers)
            self.assertEqual(response.status_code,401)

    async def test_omitted_preconditions_and_invalid_pagination_are_rejected(self):
        self.user.role='admin'; app.dependency_overrides[current_user]=lambda:self.user
        with patch('app.api.bindings.assign_binding') as assignment:
            body=self.body(); body.pop('expected_device_binding_id')
            self.assertEqual((await self.client.put('/api/v1/device-bindings',json=body)).status_code,422)
            for query in ['limit=201','offset=-1','binding_status=other']:
                self.assertEqual((await self.client.get('/api/v1/device-bindings?'+query)).status_code,422)
            assignment.assert_not_called()
