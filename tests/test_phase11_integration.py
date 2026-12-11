"""Final A/B cloud scenarios on real PostGIS, with all fixtures rolled back.

ASGI requests exercise the real application; they do not replace native TCP,
browser rendering, physical App control or actual device safety measurements.
"""
from datetime import datetime, timezone
import os
import unittest
from sqlalchemy import text
import test_api_integration as api
import test_cone_integration as cones


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'TEST_DATABASE_URL absent; Phase 11 real A/B database scenarios not verified')
class FinalScenarioTests(unittest.TestCase):
    def setUp(self):
        api.APITests.setUp(self)
        self.counter=0

    create_device=api.APITests.create_device
    triangle_fixture=api.APITests.triangle_fixture
    hardware=cones.ConeAPITests.hardware
    pose=cones.ConeAPITests.pose
    get=cones.ConeAPITests.get
    action=cones.ConeAPITests.action
    report=cones.ConeAPITests.report
    setup_operation=cones.ConeAPITests.setup_operation
    park=cones.ConeAPITests.park

    def close_event(self,event):
        path=f"/api/v1/events/{event['id']}"
        self.assertEqual(self.client.get(path,headers=self.headers['viewer']).json()['event_status'],'active')
        for action,state in [('request-close','closing'),('close','closed')]:
            response=self.client.post(path+'/'+action,headers=self.headers['operator'],json={'description':'最终验收：管理端显式关闭'})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()['event_status'],state)
        history=self.client.get(path+'/history',headers=self.headers['viewer']).json()
        self.assertEqual([row['action'] for row in history],['created','activate','request-close','close'])
        committed=self.connection.execute(text('SELECT event_status,closed_at IS NOT NULL,ST_X(location),ST_Y(location),ST_SRID(location) FROM events WHERE id=:id'),{'id':event['id']}).one()
        self.assertEqual(tuple(committed),('closed',True,116.4,39.9,4326))

    def test_vehicle_breakdown_movement_completion_then_explicit_event_close(self):
        device,auth,event,payload=self.triangle_fixture()
        base=f"/api/v1/device-ingest/{device['device_code']}"
        self.assertEqual(self.client.post(base+'/status',headers=auth,json={'battery':80,'work_status':'standby'}).status_code,200)
        response=self.client.post('/api/v1/triangle-tasks',headers=self.headers['operator'],json=payload)
        self.assertEqual(response.status_code,201);task=response.json()
        path=f"/api/v1/triangle-tasks/{task['id']}"

        def action(name):
            nonlocal task
            response=self.client.post(path+'/'+name,headers=self.headers['operator'],json={})
            self.assertEqual(response.status_code,200);task=response.json()

        def confirm(state,point=None):
            nonlocal task
            body={'state':state,'expected_revision':task['revision']}
            if point: body.update(actual_longitude=point[0],actual_latitude=point[1])
            response=self.client.post(base+f"/triangle-tasks/{task['id']}/confirm",headers=auth,json=body)
            self.assertEqual(response.status_code,200);task=response.json()

        def position(longitude):
            response=self.client.post(base+'/position',headers=auth,json={'longitude':longitude,'latitude':39.9,'recorded_at':datetime.now(timezone.utc).isoformat(),'position_accuracy':0.5})
            self.assertEqual(response.status_code,201);self.assertTrue(response.json()['current_position_updated'])

        position(116.4);action('start');confirm('deploying')
        for point in [116.4001,116.4005,116.401]: position(point)
        confirm('deployed',(116.401,39.9));action('request-return');confirm('returning')
        position(116.4);confirm('completed',(116.4,39.9))
        self.assertEqual(task['task_status'],'completed')
        history=self.client.get(path+'/history',headers=self.headers['viewer']).json()
        self.assertEqual([row['new_status'] for row in history],['created','checking','deploying','deployed','return_requested','returning','completed'])
        self.close_event(event)
        self.assertEqual(self.client.get(path,headers=self.headers['viewer']).json()['task_status'],'completed')
        self.assertEqual(self.connection.scalar(text('SELECT count(*) FROM device_positions WHERE device_id=:id'),{'id':device['id']}),5)

    def test_manual_cones_parking_alerts_rejoin_recovery_and_explicit_event_close(self):
        operation,devices,event=self.setup_operation(active=True)
        operation=self.report(operation,devices[0],'following',control_mode='manual_app',control_link_status='connected')
        for longitude in [116.40005,116.4001,116.40015]: self.pose(devices[0],longitude,39.9)
        points=[(116.4001,39.9),(116.4002,39.9),(116.4002,39.9001)]
        for index,(hardware,point) in enumerate(zip(devices[1:],points),1):
            self.pose(hardware,*point)
            operation=self.report(operation,hardware,'following',follow_link_status='connected',actual_follow_spacing_m=1.5)
            operation=self.park(operation,hardware,'Final-park-'+str(index))
        parked=operation['members'][2]['parked_position']
        for state,kind in [('tilted','cone_tilted'),('displaced','cone_displaced')]:
            operation=self.report(operation,devices[2],state,failure_reason='最终演示 Slave-02 异常')
            response=self.client.get('/api/v1/alarms',headers=self.headers['viewer'],params={'device_id':devices[2][0]['id'],'alarm_type':kind})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()[0]['status'],'open')
            operation=self.report(operation,devices[2],'parked')
            self.assertEqual(self.client.get('/api/v1/alarms',headers=self.headers['viewer'],params={'device_id':devices[2][0]['id'],'alarm_type':kind}).json()[0]['status'],'resolved')
            self.assertEqual(operation['members'][2]['parked_position'],parked)
        geometry=operation['actual_geometry']
        self.assertEqual(geometry['type'],'LineString')
        operation=self.action(operation,'start-return')
        path=f"/api/v1/cone-operations/{operation['id']}"
        for index,hardware in enumerate(devices[1:],1):
            member=self.get(operation)['members'][index]
            response=self.client.post(path+f"/devices/{hardware[0]['id']}/rejoin-confirmation",headers=hardware[1],json={'expected_revision':member['revision'],'confirmation_id':'Final-rejoin-'+str(index),'local_result_confirmed':True})
            self.assertEqual(response.status_code,200);operation=response.json()
            operation=self.report(operation,hardware,'returning')
            self.pose(hardware,116.4,39.9)
            operation=self.report(operation,hardware,'returned')
        operation=self.report(operation,devices[0],'returning',control_mode='manual_app',control_link_status='connected')
        self.pose(devices[0],116.4,39.9)
        operation=self.report(operation,devices[0],'returned',control_mode='idle',control_link_status='connected')
        operation=self.action(operation,'complete')
        self.assertEqual(operation['operation_status'],'completed')
        self.assertEqual(operation['actual_geometry'],geometry)
        self.assertTrue(all(row['returned_at'] for row in operation['members']))
        history=self.client.get(path+'/history?limit=200',headers=self.headers['viewer']).json()
        self.assertEqual(sum(row['action']=='park-confirmed' for row in history),3)
        self.assertEqual(sum(row['action']=='rejoin-confirmed' for row in history),3)
        self.assertTrue({'control_session_started','control_session_ended'}<={row['action'] for row in history})
        timeline=self.client.get(f"/api/v1/events/{event['id']}/timeline?limit=200",headers=self.headers['viewer']).json()
        self.assertTrue({'event','cone_operation','cone_member','alarm'}<={row['type'] for row in timeline})
        self.assertTrue(self.client.get(path+'/master-track',headers=self.headers['viewer']).json())
        self.assertTrue(self.client.get(f"/api/v1/operation-logs?resource_type=cone_operation&resource_id={operation['id']}",headers=self.headers['admin']).json())
        self.close_event(event)
        self.assertEqual(self.get(operation)['operation_status'],'completed')
