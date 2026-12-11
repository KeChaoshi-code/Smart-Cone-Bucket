"""Real PostGIS cone APIs in the existing outer rollback fixture."""
from datetime import datetime, timedelta, timezone
import os
import unittest
from unittest.mock import patch
import test_api_integration as fixtures
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.models import ConeOperation, ConeOperationDevice, ConeOperationHistory, DeviceStatus


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'),'TEST_DATABASE_URL absent; manual cone API/PostGIS not verified')
class ConeAPITests(unittest.TestCase):
    def setUp(self):
        fixtures.APITests.setUp(self)
        self.counter=0
    def hardware(self,kind):
        self.counter+=1
        response=self.client.post('/api/v1/devices',headers=self.headers['admin'],json={'device_code':f'Cone-{self.counter}-{self.suffix}','name':kind,'device_type':kind})
        self.assertEqual(response.status_code,201)
        device=response.json()
        response=self.client.post(f"/api/v1/devices/{device['id']}/token",headers=self.headers['admin'])
        self.assertEqual(response.status_code,200)
        return device,{'Authorization':'Bearer '+response.json()['device_token']}
    def pose(self,hardware,longitude=116.4,latitude=39.9):
        device,headers=hardware
        base=f"/api/v1/device-ingest/{device['device_code']}"
        self.assertEqual(self.client.post(base+'/status',headers=headers,json={'work_status':'standby','battery':80}).status_code,200)
        response=self.client.post(base+'/position',headers=headers,json={'longitude':longitude,'latitude':latitude,'recorded_at':datetime.now(timezone.utc).isoformat()})
        self.assertEqual(response.status_code,201)
        return response.json()['current_status']
    def get(self,operation):
        response=self.client.get(f"/api/v1/cone-operations/{operation['id']}",headers=self.headers['viewer']); self.assertEqual(response.status_code,200)
        return response.json()
    def action(self,operation,name,expected=200,**extra):
        operation=self.get(operation)
        response=self.client.post(f"/api/v1/cone-operations/{operation['id']}/{name}",headers=self.headers['operator'],json={'expected_revision':operation['revision'],'local_result_confirmed':True,**extra})
        self.assertEqual(response.status_code,expected)
        return response.json() if expected==200 else operation
    def report(self,operation,hardware,state,expected=200,**extra):
        operation=self.get(operation); device,headers=hardware
        member=next(row for row in operation['members'] if row['device_id']==device['id'])
        data={'operation_id':operation['id'],'expected_revision':member['revision'],'device_operation_status':state,'recorded_at':datetime.now(timezone.utc).isoformat(),**extra}
        response=self.client.post(f"/api/v1/device-ingest/{device['device_code']}/cone-operation-status",headers=headers,json=data)
        self.assertEqual(response.status_code,expected)
        return response.json() if expected==200 else operation
    def setup_operation(self,slaves=3,active=False):
        master=self.hardware('master_cone'); devices=[master]+[self.hardware('slave_cone') for _ in range(slaves)]
        response=self.client.post('/api/v1/events',headers=self.headers['operator'],json={'event_code':'ConeEvent-'+self.suffix,'event_type':'road_maintenance','title':'人工主控养护作业','latitude':39.9,'longitude':116.4})
        self.assertEqual(response.status_code,201); event=response.json()
        self.assertEqual(self.client.post(f"/api/v1/events/{event['id']}/activate",headers=self.headers['operator'],json={}).status_code,200)
        response=self.client.post('/api/v1/cone-operations',headers=self.headers['operator'],json={'operation_code':'ConeOperation-'+self.suffix,'name':'人工主控作业','event_id':event['id'],'master_device_id':master[0]['id']})
        self.assertEqual(response.status_code,201); operation=response.json()
        for sequence,hardware in enumerate(devices[1:],1):
            response=self.client.post(f"/api/v1/cone-operations/{operation['id']}/devices",headers=self.headers['operator'],json={'expected_revision':operation['revision'],'device_id':hardware[0]['id'],'role':'slave','sequence_no':sequence})
            self.assertEqual(response.status_code,200); operation=response.json()
        for hardware in devices: self.pose(hardware)
        if active:
            operation=self.action(operation,'start-grouping')
            for hardware in devices: operation=self.report(operation,hardware,'assigned')
            operation=self.action(operation,'mark-ready'); operation=self.action(operation,'start')
            for hardware in devices: operation=self.report(operation,hardware,'following')
        return operation,devices,event
    def park(self,operation,hardware,confirmation,expected=200,headers=None):
        operation=self.get(operation); member=next(row for row in operation['members'] if row['device_id']==hardware[0]['id'])
        data={'expected_revision':member['revision'],'confirmation_id':confirmation,'local_result_confirmed':True}
        response=self.client.post(f"/api/v1/cone-operations/{operation['id']}/devices/{hardware[0]['id']}/park-confirmation",headers=headers or hardware[1],json=data)
        self.assertEqual(response.status_code,expected)
        return response.json() if expected==200 else operation

    def test_park_rejoin_return_and_event_independence(self):
        operation,devices,event=self.setup_operation(active=True)
        path=f"/api/v1/cone-operations/{operation['id']}"
        self.pose(devices[1],116.4001,39.9)
        operation=self.park(operation,devices[1],'park-1')
        self.assertEqual(operation['members'][1]['parked_position']['coordinates'],[116.4001,39.9])
        self.assertTrue(all(row['device_operation_status']=='following' for row in operation['members'][2:]))
        self.pose(devices[2],116.4002,39.9); operation=self.park(operation,devices[2],'park-2')
        self.pose(devices[3],116.4002,39.9001); operation=self.park(operation,devices[3],'park-3')
        self.assertEqual(operation['actual_geometry']['type'],'LineString')
        self.assertEqual(self.client.post(path+'/complete',headers=self.headers['operator'],json={'expected_revision':operation['revision'],'local_result_confirmed':True}).status_code,409)
        operation=self.action(operation,'start-return')
        observed=operation['actual_geometry']
        for hardware in devices[1:]:
            operation=self.get(operation); member=next(row for row in operation['members'] if row['device_id']==hardware[0]['id'])
            response=self.client.post(path+f"/devices/{member['device_id']}/rejoin-confirmation",headers=hardware[1],json={'expected_revision':member['revision'],'confirmation_id':f"rejoin-{member['sequence_no']}",'local_result_confirmed':True})
            self.assertEqual(response.status_code,200)
            self.assertIsNotNone(response.json()['members'][member['sequence_no']]['parked_position'])
            operation=response.json(); operation=self.report(operation,hardware,'returning'); operation=self.report(operation,hardware,'returned')
        operation=self.report(operation,devices[0],'returning'); operation=self.report(operation,devices[0],'returned')
        operation=self.action(operation,'complete')
        self.assertEqual(operation['operation_status'],'completed'); self.assertEqual(operation['actual_geometry'],observed)
        self.assertTrue(all(row['returned_at'] for row in operation['members']))
        self.assertEqual(self.client.get(f"/api/v1/events/{event['id']}",headers=self.headers['viewer']).json()['event_status'],'active')
        self.assertEqual(self.connection.scalar(text('SELECT count(*) FROM cone_operation_devices WHERE operation_id=:id AND operation_status=\'completed\''),{'id':operation['id']}),4)
        history=self.client.get(path+'/history',headers=self.headers['viewer']).json()
        self.assertEqual(sum(entry['action']=='park-confirmed' for entry in history),3)
        self.assertEqual(sum(entry['action']=='rejoin-confirmed' for entry in history),3)
        self.assertTrue(all('fingerprint' not in entry['details'] for entry in history))
        row=self.connection.execute(text('SELECT ST_SRID(parked_position),ST_X(parked_position) FROM cone_operation_devices WHERE operation_id=:id AND sequence_no=1'),{'id':operation['id']}).one()
        self.assertEqual(tuple(row),(4326,116.4001))

    def test_unique_master_sequence_spacing_and_database_reservations(self):
        operation,devices,event=self.setup_operation()
        path=f"/api/v1/cone-operations/{operation['id']}"
        replacement=self.hardware('master_cone')
        response=self.client.post(path+'/devices',headers=self.headers['operator'],json={'expected_revision':operation['revision'],'device_id':replacement[0]['id'],'role':'master','sequence_no':0})
        self.assertEqual(response.status_code,200); operation=response.json()
        self.assertEqual(sum(row['role']=='master' for row in operation['members']),1)
        self.assertEqual(operation['master_device_id'],replacement[0]['id'])
        response=self.client.post(path+'/devices',headers=self.headers['operator'],json={'expected_revision':operation['revision'],'device_id':devices[3][0]['id'],'role':'slave','sequence_no':1,'follow_spacing_m':2.5})
        self.assertEqual(response.status_code,200); operation=response.json()
        self.assertEqual([row['sequence_no'] for row in operation['members']],[0,1,2,3])
        self.assertEqual(operation['members'][1]['effective_follow_spacing_m'],2.5)
        other=self.hardware('master_cone')
        response=self.client.post('/api/v1/cone-operations',headers=self.headers['operator'],json={'operation_code':'Other-'+self.suffix,'name':'其他作业','event_id':event['id'],'master_device_id':other[0]['id']})
        self.assertEqual(response.status_code,201); other_operation=response.json()
        duplicate=self.client.post(f"/api/v1/cone-operations/{other_operation['id']}/devices",headers=self.headers['operator'],json={'expected_revision':other_operation['revision'],'device_id':devices[1][0]['id'],'role':'slave','sequence_no':1})
        self.assertEqual(duplicate.status_code,409)
        with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
            with self.assertRaises(IntegrityError):
                with db.begin_nested():
                    # A fake terminal mirror cannot bypass the parent FK.
                    db.add(ConeOperationDevice(operation_id=other_operation['id'],operation_status='completed',master_device_id=other[0]['id'],device_id=devices[1][0]['id'],role='slave',sequence_no=1))
                    db.flush()
            with self.assertRaises(IntegrityError):
                with db.begin_nested():
                    db.add(ConeOperationDevice(operation_id=other_operation['id'],operation_status='created',master_device_id=other[0]['id'],device_id=devices[1][0]['id'],role='slave',sequence_no=1))
                    db.flush()
            self.assertEqual(db.scalar(text('SELECT 1')),1)
        operation=self.action(operation,'abort')
        duplicate=self.client.post(f"/api/v1/cone-operations/{other_operation['id']}/devices",headers=self.headers['operator'],json={'expected_revision':other_operation['revision'],'device_id':devices[1][0]['id'],'role':'slave','sequence_no':1})
        self.assertEqual(duplicate.status_code,200)

    def test_parking_auth_actual_position_retry_and_stale_positions(self):
        operation,devices,_=self.setup_operation(active=True)
        self.park(operation,devices[1],'viewer-park',403,self.headers['viewer'])
        self.park(operation,devices[1],'wrong-device',401,devices[2][1])
        self.park(operation,devices[0],'master-park',409)
        self.pose(devices[1],116.401,39.901)
        operation=self.get(operation); member=operation['members'][1]
        body={'expected_revision':member['revision'],'confirmation_id':'stable-park','local_result_confirmed':True}
        path=f"/api/v1/cone-operations/{operation['id']}/devices/{member['device_id']}/park-confirmation"
        self.assertEqual(self.client.post(path,headers=devices[1][1],json={**body,'longitude':0}).status_code,422)
        response=self.client.post(path,headers=devices[1][1],json=body); self.assertEqual(response.status_code,200)
        count=self.connection.scalar(select(func_count()).select_from(ConeOperationHistory).where(ConeOperationHistory.operation_id==operation['id']))
        with patch('app.api.cones.hub.publish') as publish:
            response=self.client.post(path,headers=devices[1][1],json=body); self.assertEqual(response.status_code,200); publish.assert_not_called()
        self.assertEqual(self.connection.scalar(select(func_count()).select_from(ConeOperationHistory).where(ConeOperationHistory.operation_id==operation['id'])),count)
        self.assertEqual(self.client.post(path,headers=devices[1][1],json={**body,'position_recorded_at':datetime.now(timezone.utc).isoformat()}).status_code,409)
        with Session(bind=self.connection,join_transaction_mode='create_savepoint') as db:
            db.get(DeviceStatus,devices[2][0]['id']).position_recorded_at=datetime.now(timezone.utc)-timedelta(minutes=3); db.commit()
        self.park(operation,devices[2],'stale-park',409)

    def test_observed_region_requires_closed_track_for_polygon(self):
        operation,devices,_=self.setup_operation(active=True)
        for hardware,point in zip(devices[1:],[(116.4001,39.9),(116.4002,39.9),(116.4002,39.9001)]):
            self.pose(hardware,*point); operation=self.park(operation,hardware,'p-'+str(hardware[0]['id']))
        path=f"/api/v1/cone-operations/{operation['id']}"
        operation=self.get(operation)
        response=self.client.patch(path,headers=self.headers['operator'],json={'expected_revision':operation['revision'],'layout_label':'enclosure'})
        self.assertEqual(response.status_code,200); self.assertEqual(response.json()['actual_geometry']['type'],'LineString')
        for point in [(116.4,39.9),(116.4004,39.9),(116.4004,39.9004),(116.4,39.9)]: self.pose(devices[0],*point)
        operation=self.report(operation,devices[0],'following')
        self.assertEqual(operation['actual_geometry']['type'],'Polygon')
        row=self.connection.execute(text('SELECT ST_SRID(actual_geometry),ST_IsValid(actual_geometry) FROM cone_operations WHERE id=:id'),{'id':operation['id']}).one()
        self.assertEqual(tuple(row),(4326,True))
        samples=self.client.get(path+'/master-track?limit=1',headers=self.headers['viewer']).json()
        self.assertEqual(len(samples),1); self.assertEqual(samples[0]['position']['coordinates'],[116.4,39.9])
        self.assertEqual(self.client.get(path+'/master-track?limit=1001',headers=self.headers['viewer']).status_code,422)

    def test_displacement_recovery_keeps_park_anchor_and_other_followers(self):
        operation,devices,_=self.setup_operation(active=True)
        self.pose(devices[1],116.4001,39.9); operation=self.park(operation,devices[1],'anchor')
        anchor=operation['members'][1]['parked_position']
        self.pose(devices[1],116.4003,39.9); operation=self.report(operation,devices[1],'displaced',failure_reason='现场位移')
        self.assertEqual(operation['members'][1]['parked_position'],anchor)
        self.assertEqual(operation['members'][2]['device_operation_status'],'following')
        self.report(operation,devices[1],'parked',409)
        self.pose(devices[1],116.4001,39.9); operation=self.report(operation,devices[1],'parked')
        self.assertEqual(operation['members'][1]['parked_position'],anchor)
        self.assertIsNone(operation['members'][1]['failure_reason'])
        with patch('app.api.cones.hub.publish') as publish:
            self.report(operation,devices[1],'following',409); publish.assert_not_called()

    def test_group_readiness_and_permissions_cannot_be_bypassed(self):
        operation,devices,_=self.setup_operation()
        path=f"/api/v1/cone-operations/{operation['id']}"
        self.assertEqual(self.client.post(path+'/start-grouping',headers=self.headers['viewer'],json={'expected_revision':operation['revision'],'local_result_confirmed':True}).status_code,403)
        operation=self.action(operation,'start-grouping')
        self.action(operation,'mark-ready',409)
        for hardware in devices: operation=self.report(operation,hardware,'assigned')
        operation=self.action(operation,'mark-ready')
        self.assertEqual(self.client.patch(path,headers=self.headers['operator'],json={'expected_revision':operation['revision'],'default_follow_spacing_m':2}).status_code,409)
        self.assertEqual(self.client.request('DELETE',path+f"/devices/{devices[1][0]['id']}",headers=self.headers['operator'],json={'expected_revision':operation['revision'],'local_result_confirmed':True}).status_code,409)
        self.assertEqual(self.client.post(f"/api/v1/device-ingest/{devices[1][0]['device_code']}/cone-operation-status",headers=self.headers['admin'],json={'operation_id':operation['id'],'expected_revision':operation['members'][1]['revision'],'device_operation_status':'following','recorded_at':datetime.now(timezone.utc).isoformat()}).status_code,401)


def func_count():
    from sqlalchemy import func
    return func.count()
