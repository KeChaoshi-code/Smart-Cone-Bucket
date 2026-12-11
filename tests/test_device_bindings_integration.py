"""Real PostgreSQL/PostGIS binding and App routing; fixtures roll back entirely."""
from datetime import datetime, timezone
import os
import secrets
import unittest
from unittest.mock import patch
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
import test_api_integration as fixtures
from app.core.security import verify_password
from app.models import Device, DeviceBinding, DevicePosition, DeviceStatus, User


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'), 'TEST_DATABASE_URL absent; real App binding/routing not verified')
class DeviceBindingAPITests(unittest.TestCase):
    def setUp(self):
        fixtures.APITests.setUp(self)
        self.counter=secrets.randbelow(1000)
        self.binding_code=f'{secrets.randbelow(1000000):06d}'

    def hardware(self, kind='triangle'):
        for _ in range(1000):
            self.counter=(self.counter+1)%1000
            code=f'EIE-{self.counter:03d}'
            if self.connection.scalar(select(Device.id).where(Device.device_code==code)) is None:break
        else:self.fail('No unused EIE code available for rollback fixture')
        response=self.client.post('/api/v1/devices/register',headers=self.headers['admin'],json={
            'device_code':code,'device_type':kind,'name':'绑定验证设备'})
        self.assertEqual(response.status_code,201)
        device=response.json()
        response=self.client.post(f"/api/v1/devices/{device['id']}/token",headers=self.headers['admin'])
        self.assertEqual(response.status_code,200)
        auth={'Authorization':'Bearer '+response.json()['device_token']}
        identity={'device_code':code,'device_type':kind,'binding_code':self.binding_code}
        response=self.client.post(f'/api/v1/device-ingest/{code}/identify',headers=auth,json=identity)
        self.assertEqual(response.status_code,200)
        self.assertNotIn(self.binding_code,response.text)
        return device,auth

    def bind(self, hardware, role='operator', expected=201, **changes):
        device,_=hardware
        body={'username':role+'-'+self.suffix,'password':self.password,
              'device_code':device['device_code'],'binding_code':self.binding_code,**changes}
        response=self.client.post('/api/v1/device-bindings/bind',json=body)
        self.assertEqual(response.status_code,expected, 'Binding response withheld')
        self.assertNotIn(self.password,response.text);self.assertNotIn(self.binding_code,response.text)
        return response

    def app_auth(self, hardware, role='operator'):
        value=self.bind(hardware,role).json()
        return value,{'Authorization':'Bearer '+value['access_token']}

    def incident(self):
        response=self.client.post('/api/v1/events',headers=self.headers['admin'],json={
            'event_type':'vehicle_breakdown','longitude':116.4,'latitude':39.9})
        self.assertEqual(response.status_code,201)
        return response.json()

    def task_body(self, event):
        return {'task_code':'BoundTask-'+self.suffix,'event_id':event['id'],'road_scene':'城市道路',
                'traffic_direction':'东向','target_distance_m':50,'target_longitude':116.4005,'target_latitude':39.9}

    def test_admin_registration_unique_code_format_and_no_anonymous_trust(self):
        hardware=self.hardware();device,auth=hardware
        packet={'device_code':device['device_code'],'device_type':'triangle','binding_code':self.binding_code}
        path=f"/api/v1/device-ingest/{device['device_code']}/identify"
        self.assertEqual(self.client.post(path,json=packet).status_code,401)
        self.assertEqual(self.client.post('/api/v1/devices/register',headers=self.headers['admin'],json={
            'device_code':device['device_code'],'device_type':'triangle','name':'重复'}).status_code,409)
        for code in ['EIE-1','EIE-ABC','eie-001','other']:
            self.assertEqual(self.client.post('/api/v1/devices/register',headers=self.headers['admin'],json={
                'device_code':code,'device_type':'triangle','name':'格式错误'}).status_code,422)
        wrong_code='EIE-000' if device['device_code']!='EIE-000' else 'EIE-001'
        self.assertIn(self.client.post(f'/api/v1/device-ingest/{wrong_code}/identify',headers=auth,json=packet).status_code,{401,404})

    def test_path_body_type_token_mismatch_fail_before_mutating_status_or_hash(self):
        device,auth=self.hardware();other,other_auth=self.hardware()
        path=f"/api/v1/device-ingest/{device['device_code']}/status"
        original=self.connection.scalar(select(Device.binding_code_hash).where(Device.id==device['id']))
        body={'device_code':other['device_code'],'device_type':'triangle','binding_code':'999999','battery':85}
        self.assertEqual(self.client.post(path,headers=auth,json=body).status_code,409)
        self.assertEqual(self.client.post(path,headers=auth,json={**body,'device_code':device['device_code'],'device_type':'master_cone'}).status_code,409)
        self.assertEqual(self.client.post(path,headers=other_auth,json={'battery':85}).status_code,401)
        self.assertEqual(self.client.post(path,headers=self.headers['admin'],json={'battery':85}).status_code,401)
        self.assertEqual(self.connection.scalar(select(Device.binding_code_hash).where(Device.id==device['id'])),original)
        self.assertIsNone(self.connection.scalar(select(DeviceStatus.battery).where(DeviceStatus.device_id==device['id'])))

    def test_bind_authentication_and_code_failures(self):
        hardware=self.hardware()
        self.assertEqual(self.bind(hardware,expected=401,password='wrong-password').json()['error']['code'],'INVALID_CREDENTIALS')
        self.assertEqual(self.bind(hardware,expected=401,username='missing-'+self.suffix).json()['error']['code'],'INVALID_CREDENTIALS')
        bad='999999' if self.binding_code!='999999' else '111111'
        self.assertEqual(self.bind(hardware,expected=403,binding_code=bad).json()['error']['code'],'INVALID_BINDING_CODE')
        with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
            db.get(Device,hardware[0]['id']).binding_code_hash=None;db.commit()
        self.assertEqual(self.bind(hardware,expected=403).json()['error']['code'],'INVALID_BINDING_CODE')
        self.assertEqual(self.connection.scalar(select(text('count(*)')).select_from(DeviceBinding).where(DeviceBinding.device_id==hardware[0]['id'])),0)

    def test_unknown_device_slave_and_disabled_device_cannot_bind(self):
        hardware=self.hardware('slave_cone')
        self.assertEqual(self.bind(hardware,expected=409).json()['error']['code'],'DEVICE_TYPE_MISMATCH')
        device,_=self.hardware()
        self.client.patch(f"/api/v1/devices/{device['id']}",headers=self.headers['admin'],json={'enabled':False})
        self.assertEqual(self.bind((device,None),expected=403).json()['error']['code'],'DEVICE_DISABLED')
        with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
            unknown=next(f'EIE-{i:03d}' for i in range(1000) if db.scalar(select(Device.id).where(Device.device_code==f'EIE-{i:03d}')) is None)
        self.assertEqual(self.bind(hardware,expected=404,device_code=unknown).json()['error']['code'],'DEVICE_NOT_FOUND')

    def test_binding_snapshot_hashes_and_no_client_user_id(self):
        hardware=self.hardware();value,auth=self.app_auth(hardware)
        device=hardware[0]
        row=self.connection.execute(select(DeviceBinding.user_id,DeviceBinding.device_id,DeviceBinding.binding_status).where(DeviceBinding.id==value['binding_id'])).one()
        self.assertEqual(tuple(row),(value['user']['id'],device['id'],'active'))
        digest=self.connection.scalar(select(Device.binding_code_hash).where(Device.id==device['id']))
        self.assertTrue(verify_password(self.binding_code,digest));self.assertNotEqual(digest,self.binding_code)
        current=self.client.get('/api/v1/my-device',headers=auth)
        self.assertEqual(current.status_code,200);self.assertEqual(current.json()['device_id'],device['id'])
        self.assertNotIn('hash',current.text)
        self.bind(hardware,role='viewer',expected=422,user_id=value['user']['id'])

    def test_duplicate_user_device_exclusivity_and_soft_unbind_rebind(self):
        first=self.hardware();second=self.hardware()
        binding,auth=self.app_auth(first)
        self.assertEqual(self.bind(first,expected=409).json()['error']['code'],'USER_ALREADY_BOUND')
        self.assertEqual(self.bind(second,expected=409).json()['error']['code'],'USER_ALREADY_BOUND')
        self.assertEqual(self.bind(first,role='viewer',expected=409).json()['error']['code'],'DEVICE_ALREADY_BOUND')
        path=f"/api/v1/device-bindings/{binding['binding_id']}"
        self.assertEqual(self.client.delete(path,headers=self.headers['viewer']).status_code,403)
        self.assertEqual(self.client.delete(path,headers=auth).json()['binding_status'],'inactive')
        self.assertEqual(self.client.get('/api/v1/my-device',headers=auth).status_code,404)
        rebound=self.bind(second).json()
        self.assertNotEqual(rebound['binding_id'],binding['binding_id'])
        self.assertEqual(self.client.delete(f"/api/v1/device-bindings/{rebound['binding_id']}",headers=self.headers['admin']).status_code,200)
        self.assertEqual(self.client.get('/api/v1/triangle-tasks',headers=self.headers['operator']).status_code,404)

    def test_database_rejects_both_duplicate_active_keys_and_preserves_inactive_history(self):
        first=self.hardware();second=self.hardware();value,_=self.app_auth(first)
        with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
            other=db.scalar(select(User).where(User.username=='viewer-'+self.suffix))
            for uid,did in [(value['user']['id'],second[0]['id']),(other.id,first[0]['id'])]:
                with self.assertRaises(IntegrityError):
                    with db.begin_nested():
                        db.add(DeviceBinding(user_id=uid,device_id=did,binding_status='active'));db.flush()
            db.add(DeviceBinding(user_id=value['user']['id'],device_id=first[0]['id'],binding_status='inactive'))
            db.flush()
            with self.assertRaises(IntegrityError):
                with db.begin_nested():
                    db.add(DeviceBinding(user_id=other.id,device_id=second[0]['id'],binding_status='invalid'));db.flush()

    def test_app_triangle_task_resolves_bound_device_and_denies_other_device_access(self):
        first=self.hardware();second=self.hardware();_,auth=self.app_auth(first)
        event=self.incident();body=self.task_body(event)
        wrong=self.client.post('/api/v1/triangle-tasks',headers=auth,json={**body,'device_id':second[0]['id']})
        self.assertEqual(wrong.status_code,403)
        response=self.client.post('/api/v1/triangle-tasks',headers=auth,json=body)
        self.assertEqual(response.status_code,201)
        task=response.json();self.assertEqual(task['device_id'],first[0]['id'])
        device_tasks=self.client.get(f"/api/v1/device-ingest/{first[0]['device_code']}/triangle-tasks",headers=first[1])
        self.assertIn(task['id'],[item['id'] for item in device_tasks.json()])
        self.assertNotIn(task['id'],[item['id'] for item in self.client.get(f"/api/v1/device-ingest/{second[0]['device_code']}/triangle-tasks",headers=second[1]).json()])
        for suffix in ['', '/status','/positions']:
            self.assertEqual(self.client.get(f"/api/v1/devices/{second[0]['id']}"+suffix,headers=auth).status_code,403)
        self.assertEqual([d['id'] for d in self.client.get('/api/v1/devices',headers=auth).json()],[first[0]['id']])
        self.assertEqual([d['device_id'] for d in self.client.get('/api/v1/device-statuses',headers=auth).json()],[first[0]['id']])
        self.assertEqual(self.client.post(f"/api/v1/devices/{first[0]['id']}/token",headers=auth).status_code,403)
        # Existing Web token for a bound ordinary user is equally restricted.
        self.assertEqual(self.client.get(f"/api/v1/devices/{second[0]['id']}",headers=self.headers['operator']).status_code,403)

    def test_app_task_queries_and_actions_cannot_cross_user_bindings(self):
        first=self.hardware();second=self.hardware()
        _,auth=self.app_auth(first)
        event=self.incident();body=self.task_body(event)
        other=self.client.post('/api/v1/triangle-tasks',headers=self.headers['admin'],json={**body,'device_id':second[0]['id']}).json()
        self.assertEqual(self.client.get('/api/v1/triangle-tasks',headers=auth).json(),[])
        for suffix in ['', '/history']:
            self.assertEqual(self.client.get(f"/api/v1/triangle-tasks/{other['id']}"+suffix,headers=auth).status_code,403)
        self.assertEqual(self.client.post(f"/api/v1/triangle-tasks/{other['id']}/abort",headers=auth).status_code,403)
        self.assertEqual(self.client.get(f"/api/v1/triangle-tasks/{other['id']}",headers=self.headers['admin']).status_code,200)

    def test_master_app_operation_routes_to_master_and_slave_feedback_returns_to_owner(self):
        master=self.hardware('master_cone');other=self.hardware('master_cone');slave=self.hardware('slave_cone')
        _,auth=self.app_auth(master);event=self.incident()
        body={'operation_code':'BoundCone-'+self.suffix,'name':'绑定主桶作业','event_id':event['id']}
        self.assertEqual(self.client.post('/api/v1/cone-operations',headers=auth,json={**body,'master_device_id':other[0]['id']}).status_code,403)
        response=self.client.post('/api/v1/cone-operations',headers=auth,json=body)
        self.assertEqual(response.status_code,201);operation=response.json()
        self.assertEqual(operation['master_device_id'],master[0]['id'])
        response=self.client.post(f"/api/v1/cone-operations/{operation['id']}/devices",headers=auth,json={
            'expected_revision':operation['revision'],'device_id':slave[0]['id'],'role':'slave','sequence_no':1})
        self.assertEqual(response.status_code,200)
        queried=self.client.get(f"/api/v1/device-ingest/{master[0]['device_code']}/cone-operations",headers=master[1])
        self.assertIn(operation['id'],[op['id'] for op in queried.json()])
        with patch('app.realtime.hub.hub.publish_to_user') as directed:
            response=self.client.post(f"/api/v1/device-ingest/{slave[0]['device_code']}/status",headers=slave[1],json={'battery':85})
            self.assertEqual(response.status_code,200)
        owner=self.connection.scalar(select(User.id).where(User.username=='operator-'+self.suffix))
        self.assertTrue(any(call.args[0]==owner and call.args[1]=='device_status_updated' for call in directed.call_args_list))

    def test_status_position_and_alarm_are_persisted_and_directed_to_only_binding_owner(self):
        first=self.hardware();second=self.hardware();value,_=self.app_auth(first)
        other=self.bind(second,role='viewer').json()
        with patch('app.realtime.hub.hub.publish_to_user') as directed:
            path=f"/api/v1/device-ingest/{first[0]['device_code']}"
            response=self.client.post(path+'/status',headers=first[1],json={
                'device_code':first[0]['device_code'],'device_type':'triangle','binding_code':self.binding_code,'battery':10,'work_status':'standby'})
            self.assertEqual(response.status_code,200)
            response=self.client.post(path+'/position',headers=first[1],json={
                'longitude':116.4,'latitude':39.9,'recorded_at':datetime.now(timezone.utc).isoformat()})
            self.assertEqual(response.status_code,201)
        kinds={call.args[1] for call in directed.call_args_list}
        self.assertTrue({'device_status_updated','device_position_updated','alarm_created'}<=kinds)
        self.assertTrue(all(call.args[0]==value['user']['id'] for call in directed.call_args_list))
        self.assertNotEqual(value['user']['id'],other['user']['id'])
        self.assertEqual(self.connection.scalar(select(DeviceStatus.battery).where(DeviceStatus.device_id==first[0]['id'])),10)
        self.assertEqual(self.connection.scalar(select(DevicePosition.device_id).where(DevicePosition.id==response.json()['position']['id'])),first[0]['id'])
        self.assertEqual(self.client.get('/api/v1/devices',headers=self.headers['admin']).status_code,200)

    def test_fresh_app_login_is_scoped_before_binding_and_tokens_are_not_device_credentials(self):
        hardware=self.hardware()
        response=self.client.post('/api/v1/auth/login',json={'username':'operator-'+self.suffix,'password':self.password,'client_type':'app'})
        self.assertEqual(response.status_code,200)
        auth={'Authorization':'Bearer '+response.json()['access_token']}
        self.assertEqual(self.client.get('/api/v1/my-device',headers=auth).status_code,404)
        self.assertEqual(self.client.get('/api/v1/devices',headers=auth).status_code,404)
        self.assertEqual(self.client.post(f"/api/v1/device-ingest/{hardware[0]['device_code']}/status",headers=auth,json={'battery':80}).status_code,401)

    def test_real_ws_verifier_tracks_binding_and_soft_unbind_without_promoting_app_to_global(self):
        from app.api.realtime import get_ws_verifier
        hardware=self.hardware();binding,auth=self.app_auth(hardware)
        factory=lambda:Session(bind=self.connection,join_transaction_mode='create_savepoint')
        token=auth['Authorization'].split(' ',1)[1]
        with patch('app.api.realtime.get_session_factory',return_value=factory):
            verify=get_ws_verifier()
            principal=verify(token)
            self.assertFalse(principal.global_access);self.assertEqual(principal.binding_id,binding['binding_id'])
            self.assertTrue(verify(self.headers['admin']['Authorization'].split(' ',1)[1]).global_access)
            response=self.client.delete(f"/api/v1/device-bindings/{binding['binding_id']}",headers=auth)
            self.assertEqual(response.status_code,200)
            self.assertIsNone(verify(token).binding_id);self.assertFalse(verify(token).global_access)
            legacy=verify(self.headers['operator']['Authorization'].split(' ',1)[1])
            self.assertFalse(legacy.global_access);self.assertIsNone(legacy.binding_id)

    def test_admin_binding_list_permissions_filters_and_inactive_history(self):
        first=self.hardware();binding,auth=self.app_auth(first)
        self.assertEqual(self.client.get('/api/v1/device-bindings',headers=auth).status_code,403)
        self.assertEqual(self.client.get('/api/v1/device-bindings',headers=self.headers['viewer']).status_code,403)
        response=self.client.get('/api/v1/device-bindings?binding_status=active&limit=200',headers=self.headers['admin'])
        self.assertEqual(response.status_code,200);self.assertEqual(response.headers['cache-control'],'no-store')
        self.assertIn(binding['binding_id'],[row['binding_id'] for row in response.json()])
        self.assertNotIn('hash',response.text);self.assertNotIn(self.password,response.text)
        self.assertEqual(self.client.delete(f"/api/v1/device-bindings/{binding['binding_id']}",headers=self.headers['admin']).status_code,200)
        rows=self.client.get('/api/v1/device-bindings?binding_status=inactive&limit=200',headers=self.headers['admin']).json()
        self.assertIn(binding['binding_id'],[row['binding_id'] for row in rows])
        self.assertTrue(all(row['binding_status']=='inactive' for row in rows))

    def test_admin_can_assign_existing_legacy_device_without_changing_credentials(self):
        device,device_auth=fixtures.APITests.create_device(self)
        user_id=self.connection.scalar(select(User.id).where(User.username=='operator-'+self.suffix))
        body={'user_id':user_id,'device_id':device['id'],
              'expected_user_binding_id':None,'expected_device_binding_id':None}
        response=self.client.put('/api/v1/device-bindings',headers=self.headers['admin'],json=body)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['device']['device_code'],device['device_code'])
        self.assertEqual(response.json()['user']['id'],user_id)
        self.assertIsNone(self.connection.scalar(select(Device.binding_code_hash).where(Device.id==device['id'])))
        response=self.client.get('/api/v1/my-device',headers=self.headers['operator'])
        self.assertEqual(response.status_code,200);self.assertEqual(response.json()['device_id'],device['id'])
        response=self.client.post(f"/api/v1/device-ingest/{device['device_code']}/status",headers=device_auth,json={'battery':85})
        self.assertEqual(response.status_code,200)

    def test_admin_reassigns_both_sides_atomically_and_routes_feedback_to_new_owner(self):
        first=self.hardware();second=self.hardware()
        original,auth=self.app_auth(first);displaced,other_auth=self.app_auth(second,role='viewer')
        event=self.incident()
        response=self.client.post('/api/v1/triangle-tasks',headers=auth,json=self.task_body(event))
        self.assertEqual(response.status_code,201);task=response.json()
        hashes=list(self.connection.execute(select(Device.id,Device.device_token_hash,Device.binding_code_hash).where(
            Device.id.in_([first[0]['id'],second[0]['id']])).order_by(Device.id)))
        body={'user_id':original['user']['id'],'device_id':second[0]['id'],
              'expected_user_binding_id':original['binding_id'],'expected_device_binding_id':displaced['binding_id']}
        with patch('app.realtime.hub.hub.close_user') as close:
            response=self.client.put('/api/v1/device-bindings',headers=self.headers['admin'],json=body)
        self.assertEqual(response.status_code,200);replacement=response.json()
        self.assertEqual({call.args[0] for call in close.call_args_list},{original['user']['id'],displaced['user']['id']})
        rows=list(self.connection.execute(select(DeviceBinding.id,DeviceBinding.binding_status).where(
            DeviceBinding.id.in_([original['binding_id'],displaced['binding_id']]))))
        self.assertTrue(all(row.binding_status=='inactive' for row in rows))
        self.assertEqual(self.client.get('/api/v1/my-device',headers=auth).json()['device_id'],second[0]['id'])
        self.assertEqual(self.client.get('/api/v1/my-device',headers=other_auth).status_code,404)
        self.assertEqual(self.client.get(f"/api/v1/triangle-tasks/{task['id']}",headers=auth).status_code,403)
        # Existing work and device credentials remain tied to their original hardware.
        queried=self.client.get(f"/api/v1/device-ingest/{first[0]['device_code']}/triangle-tasks",headers=first[1])
        self.assertIn(task['id'],[row['id'] for row in queried.json()])
        self.assertEqual(hashes,list(self.connection.execute(select(Device.id,Device.device_token_hash,Device.binding_code_hash).where(
            Device.id.in_([first[0]['id'],second[0]['id']])).order_by(Device.id))))
        with patch('app.realtime.hub.hub.publish_to_user') as directed:
            response=self.client.post(f"/api/v1/device-ingest/{second[0]['device_code']}/status",headers=second[1],json={'battery':85})
        self.assertEqual(response.status_code,200)
        self.assertTrue(directed.called);self.assertTrue(all(call.args[0]==original['user']['id'] for call in directed.call_args_list))
        self.assertTrue(all(call.kwargs['binding_id']==replacement['binding_id'] for call in directed.call_args_list))
        logs=self.client.get('/api/v1/operation-logs?action=binding_assigned&resource_type=device_binding',headers=self.headers['admin']).json()
        self.assertIn(replacement['binding_id'],[row['resource_id'] for row in logs])

    def test_admin_stale_snapshot_and_failed_commit_preserve_old_binding(self):
        first=self.hardware();second=self.hardware();binding,_=self.app_auth(first)
        body={'user_id':binding['user']['id'],'device_id':second[0]['id'],
              'expected_user_binding_id':None,'expected_device_binding_id':None}
        response=self.client.put('/api/v1/device-bindings',headers=self.headers['admin'],json=body)
        self.assertEqual(response.status_code,409);self.assertEqual(response.json()['error']['code'],'STALE_BINDING')
        body['expected_user_binding_id']=binding['binding_id']
        from app.services.audit import record as actual_record
        def fail_after_replacement_flush(db,action,*args,**kwargs):
            if action=='binding_assigned':raise RuntimeError('private-write-error')
            return actual_record(db,action,*args,**kwargs)
        with patch('app.services.bindings.record',side_effect=fail_after_replacement_flush),patch('app.realtime.hub.hub.close_user') as close:
            response=self.client.put('/api/v1/device-bindings',headers=self.headers['admin'],json=body)
        self.assertEqual(response.status_code,500);self.assertNotIn('private-write-error',response.text);close.assert_not_called()
        rows=list(self.connection.execute(select(DeviceBinding.device_id,DeviceBinding.binding_status).where(DeviceBinding.user_id==binding['user']['id'])))
        self.assertEqual([tuple(row) for row in rows],[(first[0]['id'],'active')])
        # Same-pair retries are harmless and create no duplicate active/history rows.
        same={**body,'device_id':first[0]['id'],'expected_device_binding_id':binding['binding_id']}
        with patch('app.realtime.hub.hub.close_user') as close:
            response=self.client.put('/api/v1/device-bindings',headers=self.headers['admin'],json=same)
        self.assertEqual(response.status_code,200);self.assertEqual(response.json()['binding_id'],binding['binding_id']);close.assert_not_called()

    def test_admin_assignment_rejects_disabled_accounts_devices_and_slaves(self):
        first=self.hardware();slave=self.hardware('slave_cone');binding,_=self.app_auth(first)
        body={'user_id':binding['user']['id'],'device_id':slave[0]['id'],
              'expected_user_binding_id':binding['binding_id'],'expected_device_binding_id':None}
        response=self.client.put('/api/v1/device-bindings',headers=self.headers['admin'],json=body)
        self.assertEqual(response.status_code,409);self.assertEqual(response.json()['error']['code'],'DEVICE_TYPE_MISMATCH')
        second=self.hardware()
        self.assertEqual(self.client.patch(f"/api/v1/devices/{second[0]['id']}",headers=self.headers['admin'],json={'enabled':False}).status_code,200)
        body['device_id']=second[0]['id']
        response=self.client.put('/api/v1/device-bindings',headers=self.headers['admin'],json=body)
        self.assertEqual(response.status_code,409);self.assertEqual(response.json()['error']['code'],'DEVICE_DISABLED')
        with self.database_session() as db:
            user=db.get(User,binding['user']['id']);user.enabled=False;db.commit()
        body['device_id']=first[0]['id'];body['expected_device_binding_id']=binding['binding_id']
        response=self.client.put('/api/v1/device-bindings',headers=self.headers['admin'],json=body)
        self.assertEqual(response.status_code,409);self.assertEqual(response.json()['error']['code'],'USER_DISABLED')
        self.assertEqual(self.connection.scalar(select(DeviceBinding.binding_status).where(DeviceBinding.id==binding['binding_id'])),'active')
