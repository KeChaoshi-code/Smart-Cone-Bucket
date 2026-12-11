"""Live Phase 8 API/PostGIS acceptance; all fixtures roll back, never SQLite."""
from datetime import datetime,timedelta,timezone
import os
import unittest
from unittest.mock import patch
from sqlalchemy import select
from sqlalchemy.orm import Session
import test_api_integration as fixtures
import test_cone_integration as cone_fixtures
from app.models import Alarm,DeviceStatus,OperationLog
from app.services.alarm_worker import sweep


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'TEST_DATABASE_URL absent; Phase 8 real API/PostGIS not verified')
class AlarmAPITests(unittest.TestCase):
    setUp=fixtures.APITests.setUp
    create_device=fixtures.APITests.create_device

    def lookup(self,device,kind='low_battery'):
        response=self.client.get('/api/v1/alarms',headers=self.headers['viewer'],params={'device_id':device['id'],'alarm_type':kind})
        self.assertEqual(response.status_code,200)
        return response.json()

    def test_low_battery_dedup_hysteresis_acknowledge_recovery_close_and_recurrence(self):
        device,auth=self.create_device();path=f"/api/v1/device-ingest/{device['device_code']}/status"
        self.assertEqual(self.client.post(path,headers=auth,json={'battery':19}).status_code,200)
        row=self.lookup(device)[0]
        self.assertEqual(row['status'],'open')
        repeat=self.client.post(path,headers=auth,json={'battery':19})
        self.assertEqual(repeat.status_code,200);self.assertEqual(len(self.lookup(device)),1)
        base=f"/api/v1/alarms/{row['id']}"
        self.assertEqual(self.client.post(base+'/acknowledge',headers=self.headers['viewer'],json={'expected_revision':row['revision']}).status_code,403)
        result=self.client.post(base+'/acknowledge',headers=self.headers['operator'],json={'expected_revision':row['revision']})
        self.assertEqual(result.status_code,200);self.assertEqual(result.json()['status'],'acknowledged')
        self.client.post(path,headers=auth,json={'battery':22})
        current=self.lookup(device)[0]
        self.assertEqual(current['status'],'acknowledged')
        self.assertEqual(self.client.post(base+'/resolve',headers=self.headers['operator'],json={'expected_revision':current['revision'],'description':'说明不能代替恢复证据'}).status_code,409)
        self.client.post(path,headers=auth,json={'battery':30})
        current=self.lookup(device)[0];self.assertEqual(current['status'],'resolved')
        self.assertEqual(self.client.post(base+'/resolve',headers=self.headers['operator'],json={'expected_revision':current['revision']}).status_code,200)
        closed=self.client.post(base+'/close',headers=self.headers['operator'],json={'expected_revision':current['revision']})
        self.assertEqual(closed.status_code,200);self.assertEqual(closed.json()['status'],'closed')
        self.client.post(path,headers=auth,json={'battery':10})
        self.assertEqual(len(self.lookup(device)),2)

    def test_battery_recovery_preserves_finished_task_alarm_association(self):
        device,auth=self.create_device()
        event=self.client.post('/api/v1/events',headers=self.headers['operator'],json={
            'event_code':'Recovery-'+self.suffix,'event_type':'road_maintenance','title':'恢复测试','longitude':116.4,'latitude':39.9}).json()
        task=self.client.post('/api/v1/triangle-tasks',headers=self.headers['operator'],json={
            'task_code':'Recovery-'+self.suffix,'device_id':device['id'],'event_id':event['id'],'road_scene':'城市道路',
            'traffic_direction':'东向','target_distance_m':50,'target_longitude':116.4005,'target_latitude':39.9}).json()
        path=f"/api/v1/device-ingest/{device['device_code']}/status"
        self.assertEqual(self.client.post(path,headers=auth,json={'battery':10}).status_code,200)
        row=self.lookup(device)[0];self.assertEqual(row['triangle_task_id'],task['id'])
        self.assertEqual(self.client.post(f"/api/v1/triangle-tasks/{task['id']}/abort",headers=self.headers['operator'],json={}).status_code,200)
        self.assertEqual(self.client.post(path,headers=auth,json={'battery':80}).status_code,200)
        recovered=self.client.get(f"/api/v1/alarms/{row['id']}",headers=self.headers['viewer']).json()
        self.assertEqual(recovered['status'],'resolved');self.assertEqual(recovered['triangle_task_id'],task['id'])

    def test_offline_sweep_and_heartbeat_recovery_use_only_fixture_device(self):
        device,auth=self.create_device()
        self.client.post(f"/api/v1/device-ingest/{device['device_code']}/status",headers=auth,json={'battery':80})
        with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
            db.get(DeviceStatus,device['id']).last_heartbeat_at=datetime.now(timezone.utc)-timedelta(seconds=121)
            db.commit()
        factory=lambda:Session(bind=self.connection,expire_on_commit=False,join_transaction_mode='create_savepoint')
        self.assertEqual(sweep(factory,device_ids=[device['id']]),1)
        rows=self.lookup(device,'device_offline');self.assertEqual(rows[0]['status'],'open')
        self.assertEqual(self.client.get(f"/api/v1/devices/{device['id']}/status",headers=self.headers['viewer']).json()['online_status'],'offline')
        self.client.post(f"/api/v1/device-ingest/{device['device_code']}/status",headers=auth,json={'battery':80})
        self.assertEqual(self.lookup(device,'device_offline')[0]['status'],'resolved')

    def test_device_report_retry_conflict_stale_and_privacy(self):
        device,auth=self.create_device();path=f"/api/v1/device-ingest/{device['device_code']}/alarms"
        body={'sample_id':'Report-'+self.suffix,'alarm_type':'sensor_error','active':True,
              'observed_at':datetime.now(timezone.utc).isoformat(),'description':'rip_device_fixturesecret'}
        first=self.client.post(path,headers=auth,json=body)
        self.assertEqual(first.status_code,200);self.assertNotIn('fixturesecret',first.text)
        second=self.client.post(path,headers=auth,json=body)
        self.assertEqual(second.status_code,200);self.assertEqual(first.json(),second.json())
        self.assertEqual(self.client.post(path,headers=auth,json={**body,'active':False}).status_code,409)
        self.assertEqual(self.client.post(path,headers=auth,json={**body,'sample_id':'Old-'+self.suffix,'observed_at':(datetime.now(timezone.utc)-timedelta(minutes=10)).isoformat()}).status_code,409)
        recovered=self.client.post(path,headers=auth,json={**body,'sample_id':'Recovered-'+self.suffix,'active':False,'observed_at':datetime.now(timezone.utc).isoformat()})
        self.assertEqual(recovered.status_code,200);self.assertEqual(recovered.json()['status'],'resolved')
        for key in ['condition_key','condition_active','condition_observed_at','payload_fingerprint']:
            self.assertNotIn(key,recovered.json())

    def test_device_identity_types_and_generated_rule_reports_cannot_be_forged(self):
        device,auth=self.create_device();path=f"/api/v1/device-ingest/{device['device_code']}/alarms"
        body={'sample_id':'Unsafe-'+self.suffix,'alarm_type':'low_battery','active':True,'observed_at':datetime.now(timezone.utc).isoformat()}
        self.assertEqual(self.client.post(path,headers=auth,json=body).status_code,422)
        self.assertEqual(self.client.post(path,headers=self.headers['admin'],json={**body,'alarm_type':'sensor_error'}).status_code,401)
        self.assertEqual(self.client.post(path,headers=auth,json={**body,'alarm_type':'cone_tilted'}).status_code,422)
        self.assertEqual(self.client.post(path,headers=auth,json={**body,'alarm_type':'sensor_error','active':False}).status_code,404)
        self.assertEqual(self.client.get('/api/v1/alarms').status_code,401)

    def test_alarm_publish_is_after_commit_and_failed_requests_are_silent(self):
        device,auth=self.create_device();path=f"/api/v1/device-ingest/{device['device_code']}/status"
        committed=[]
        def publication(kind,data):
            if kind.startswith('alarm_'):
                row=self.connection.scalar(select(Alarm.id).where(Alarm.id==data['alarm']['id']))
                self.assertIsNotNone(row);committed.append(kind)
        with patch('app.realtime.hub.hub.publish',side_effect=publication):
            self.assertEqual(self.client.post(path,headers=auth,json={'battery':10}).status_code,200)
            self.assertEqual(committed,['alarm_created'])
            self.assertEqual(self.client.post(path,headers=auth,json={'battery':-1}).status_code,422)
            self.assertEqual(committed,['alarm_created'])

    def test_triangle_history_and_event_timeline_keep_states_and_locations_independent(self):
        device,auth=self.create_device()
        self.client.post(f"/api/v1/device-ingest/{device['device_code']}/status",headers=auth,json={'battery':80})
        event=self.client.post('/api/v1/events',headers=self.headers['operator'],json={'event_code':'History-'+self.suffix,'event_type':'vehicle_breakdown','title':'历史联调','longitude':116.4,'latitude':39.9}).json()
        self.client.post(f"/api/v1/events/{event['id']}/activate",headers=self.headers['operator'],json={})
        task=self.client.post('/api/v1/triangle-tasks',headers=self.headers['operator'],json={'task_code':'History-'+self.suffix,'device_id':device['id'],'event_id':event['id'],'road_scene':'controlled','traffic_direction':'north','target_distance_m':80,'target_longitude':116.4001,'target_latitude':39.9}).json()
        task=self.client.post(f"/api/v1/triangle-tasks/{task['id']}/start",headers=self.headers['operator']).json()
        result=self.client.post(f"/api/v1/device-ingest/{device['device_code']}/triangle-tasks/{task['id']}/confirm",headers=auth,json={'state':'failed','expected_revision':task['revision'],'failure_reason':'台架测试失败'})
        self.assertEqual(result.status_code,200)
        history=self.client.get(f"/api/v1/triangle-tasks/{task['id']}/history",headers=self.headers['viewer'])
        self.assertEqual(history.status_code,200)
        self.assertEqual([item['new_status'] for item in history.json()],['created','checking','failed'])
        timeline=self.client.get(f"/api/v1/events/{event['id']}/timeline",headers=self.headers['viewer'])
        self.assertEqual(timeline.status_code,200)
        kinds={item['type'] for item in timeline.json()};self.assertTrue({'event','triangle_task','alarm'}<=kinds)
        self.assertEqual(self.client.get(f"/api/v1/events/{event['id']}",headers=self.headers['viewer']).json()['event_status'],'active')
        self.assertEqual(self.client.get(f"/api/v1/events/{event['id']}/timeline?limit=1&offset=1",headers=self.headers['viewer']).status_code,200)
        restored=self.client.post(f"/api/v1/device-ingest/{device['device_code']}/alarms",headers=auth,json={
            'sample_id':'Remediated-'+self.suffix,'alarm_type':'triangle_task_failed','active':False,
            'triangle_task_id':task['id'],'observed_at':datetime.now(timezone.utc).isoformat(),
            'description':'现场排障已完成，历史失败任务不改写'})
        self.assertEqual(restored.status_code,200);self.assertEqual(restored.json()['status'],'resolved')
        self.assertEqual(self.client.get(f"/api/v1/triangle-tasks/{task['id']}",headers=self.headers['viewer']).json()['task_status'],'failed')

    def test_audit_is_admin_only_and_never_returns_credentials(self):
        device,auth=self.create_device()
        self.client.patch(f"/api/v1/devices/{device['id']}",headers=self.headers['admin'],json={'name':'新的设备名称'})
        for role in ['operator','viewer']:
            self.assertEqual(self.client.get('/api/v1/operation-logs',headers=self.headers[role]).status_code,403)
        response=self.client.get('/api/v1/operation-logs',headers=self.headers['admin'],params={'resource_type':'device','resource_id':device['id']})
        self.assertEqual(response.status_code,200)
        self.assertTrue({'created','credential_issued','updated'}<={row['action'] for row in response.json()})
        for private in [self.password,auth['Authorization'].split(' ',1)[1],'idempotency_key','payload_fingerprint','password_hash']:
            self.assertNotIn(private,response.text)
        self.assertEqual(self.client.get('/api/v1/alarms?start_time=2026-10-13T00:00:00',headers=self.headers['viewer']).status_code,422)


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'TEST_DATABASE_URL absent; Phase 8 cone alarm/PostGIS not verified')
class ConeAlarmAPITests(unittest.TestCase):
    setUp=cone_fixtures.ConeAPITests.setUp
    hardware=cone_fixtures.ConeAPITests.hardware
    pose=cone_fixtures.ConeAPITests.pose
    get=cone_fixtures.ConeAPITests.get
    action=cone_fixtures.ConeAPITests.action
    report=cone_fixtures.ConeAPITests.report
    setup_operation=cone_fixtures.ConeAPITests.setup_operation
    park=cone_fixtures.ConeAPITests.park

    def alarm(self,device,kind):
        response=self.client.get('/api/v1/alarms',headers=self.headers['viewer'],params={'device_id':device['id'],'alarm_type':kind})
        self.assertEqual(response.status_code,200)
        self.assertEqual(len(response.json()),1)
        return response.json()[0]

    def test_measured_master_control_follow_link_and_spacing_rules(self):
        operation,devices,event=self.setup_operation(slaves=1,active=True)
        operation=self.report(operation,devices[0],'following',control_mode='manual_app',control_link_status='lost')
        self.assertEqual(self.alarm(devices[0][0],'master_control_link_lost')['status'],'open')
        operation=self.report(operation,devices[0],'following',control_mode='manual_app',control_link_status='connected')
        self.assertEqual(self.alarm(devices[0][0],'master_control_link_lost')['status'],'resolved')
        operation=self.report(operation,devices[1],'following',follow_link_status='lost',actual_follow_spacing_m=3)
        self.assertEqual(self.alarm(devices[1][0],'slave_follow_lost')['status'],'open')
        self.assertEqual(self.alarm(devices[1][0],'follow_distance_abnormal')['status'],'open')
        operation=self.report(operation,devices[1],'following',follow_link_status='connected',actual_follow_spacing_m=1.5)
        self.assertEqual(self.alarm(devices[1][0],'slave_follow_lost')['status'],'resolved')
        self.assertEqual(self.alarm(devices[1][0],'follow_distance_abnormal')['status'],'resolved')
        self.report(operation,devices[0],'following',expected=422,actual_follow_spacing_m=1.5)
        self.report(operation,devices[1],'following',expected=422,control_mode='manual_app')
        timeline=self.client.get(f"/api/v1/events/{event['id']}/timeline",headers=self.headers['viewer']).json()
        self.assertTrue(any(row['action']=='control_session_started' for row in timeline))
        self.assertTrue(any(row['type']=='alarm' for row in timeline))

    def test_tilt_and_displacement_recovery_preserve_measured_parking_evidence(self):
        operation,devices,event=self.setup_operation(slaves=1,active=True)
        operation=self.park(operation,devices[1],'Park-'+self.suffix)
        point=operation['members'][1]['parked_position']
        for state,kind in [('tilted','cone_tilted'),('displaced','cone_displaced')]:
            operation=self.report(operation,devices[1],state,failure_reason='现场异常测试')
            self.assertEqual(self.alarm(devices[1][0],kind)['status'],'open')
            operation=self.report(operation,devices[1],'parked')
            self.assertEqual(self.alarm(devices[1][0],kind)['status'],'resolved')
            self.assertEqual(operation['members'][1]['parked_position'],point)
        self.assertEqual(self.client.get(f"/api/v1/events/{event['id']}",headers=self.headers['viewer']).json()['event_status'],'active')
