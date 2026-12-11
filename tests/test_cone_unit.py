from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from pydantic import ValidationError
from app.main import app
from app.schemas.cones import ConeAction, ConeAssignment, ConeConfirmation, ConeCreate, ConeStatus
from app.services.cone_rules import next_member, next_operation, observed_geometry


class ConeRuleTests(unittest.TestCase):
    def test_operation_lifecycle_and_illegal_jumps(self):
        state='created'
        for action,expected in [('start-grouping','grouping'),('mark-ready','ready'),('start','active'),('start-return','returning'),('complete','completed')]:
            state=next_operation(state,action); self.assertEqual(state,expected)
        for state,action in [('created','complete'),('active','complete'),('ready','start-return'),('completed','start'),('aborted','resume')]:
            with self.assertRaises(ValueError): next_operation(state,action)
        self.assertEqual(next_operation('active','pause'),'paused')
        self.assertEqual(next_operation('paused','resume','active'),'active')

    def test_members_do_not_park_or_rejoin_via_generic_status(self):
        self.assertEqual(next_member('assigned','following','active'),'following')
        self.assertEqual(next_member('following','returning','returning'),'returning')
        self.assertEqual(next_member('returning','returned','returning'),'returned')
        for values in [('following','parked','active'),('parked','following','active'),('parked','rejoining','returning'),('assigned','returned','returning')]:
            with self.assertRaises(ValueError): next_member(*values)
        self.assertEqual(next_member('parked','displaced','active'),'displaced')
        self.assertEqual(next_member('displaced','parked','active','parked'),'parked')

    def test_no_target_modes_or_geometry_in_creation(self):
        values=dict(operation_code='Review-Cones',name='人工主控作业',event_id=1,master_device_id=2)
        ConeCreate(**values)
        for change in [{'target_geometry':{}},{'operation_type':'straight'},{'default_follow_spacing_m':0},{'default_follow_spacing_m':float('nan')},{'speed_limit_mps':2}]:
            with self.assertRaises(ValidationError): ConeCreate(**{**values,**change})

    def test_master_sequence_spacing_and_local_confirmation_requirements(self):
        for values in [dict(device_id=1,role='master',sequence_no=1),dict(device_id=1,role='master',sequence_no=0,follow_spacing_m=1),dict(device_id=2,role='slave',sequence_no=0)]:
            with self.assertRaises(ValidationError): ConeAssignment(expected_revision=1,**values)
        ConeAssignment(expected_revision=1,device_id=2,role='slave',sequence_no=1,follow_spacing_m=0.3)
        for values in [{},{'local_result_confirmed':False}]:
            with self.assertRaises(ValidationError): ConeAction(expected_revision=1,**values)
        with self.assertRaises(ValidationError): ConeConfirmation(expected_revision=1,confirmation_id='parking-1',local_result_confirmed=True,longitude=116.4)

    def test_status_timestamp_quality_and_configuration_validation(self):
        values=dict(operation_id=1,expected_revision=1,device_operation_status='following',recorded_at=datetime.now(timezone.utc))
        ConeStatus(**values,sequence_no=1,follow_spacing_m=1.5,communication_quality=0.9)
        for change in [{'recorded_at':datetime.now()},{'communication_quality':1.1},{'position_accuracy':-1},{'device_operation_status':'parked','target_position':{}},{'device_operation_status':'tilted'}]:
            with self.assertRaises(ValidationError): ConeStatus(**{**values,**change})

    def test_open_observed_points_never_force_a_polygon(self):
        points=[(116.4,39.9),(116.401,39.9),(116.401,39.901)]
        self.assertIsNone(observed_geometry(points[:1]))
        self.assertTrue(observed_geometry(points,enclosure=True,track_closed=False).startswith('LINESTRING'))
        self.assertTrue(observed_geometry(points,enclosure=True,track_closed=True).startswith('POLYGON'))
        self.assertIsNone(observed_geometry([points[0],points[0]]))

    def test_failed_commit_cannot_publish_completion(self):
        from app.api.cones import register_action
        operation=SimpleNamespace(id=1,event_id=2,revision=9,operation_status='returning',paused_from=None,failure_reason=None,completed_at=None)
        db=MagicMock(); db.commit.side_effect=RuntimeError('fixture commit failure')
        endpoint=next(route.endpoint for route in app.routes if getattr(route,'path','')=='/api/v1/cone-operations/{operation_id}/complete')
        with patch('app.services.cones.lock_operation',return_value=operation), patch('app.services.cones.member_rows',return_value=[SimpleNamespace(device_operation_status='returned')]), patch('app.api.cones.hub.publish') as publish:
            with self.assertRaises(RuntimeError): endpoint(1,ConeAction(expected_revision=9,local_result_confirmed=True),SimpleNamespace(id=1),db)
            publish.assert_not_called()

    def test_cloud_and_web_contain_no_chassis_control(self):
        paths=[path for path in app.openapi()['paths'] if 'cone-' in path]
        self.assertTrue(any(path.endswith('/park-confirmation') for path in paths))
        for path in paths:
            for forbidden in ['joystick','steer','motor','teleop','forward','backward','turn-left','turn-right','emergency-stop']:
                self.assertNotIn(forbidden,path)
        from app.models import ConeOperation,ConeOperationDevice
        self.assertNotIn('target_geometry',ConeOperation.__table__.columns)
        self.assertNotIn('operation_type',ConeOperation.__table__.columns)
        self.assertNotIn('target_position',ConeOperationDevice.__table__.columns)

    def test_confirmation_retry_fingerprint_ignores_revision_and_normalizes_timezone(self):
        from app.services.cones import fingerprint
        first=ConeConfirmation(expected_revision=1,confirmation_id='park-1',local_result_confirmed=True,position_recorded_at='2026-10-13T00:00:00Z')
        retry=ConeConfirmation(expected_revision=2,confirmation_id='park-1',local_result_confirmed=True,position_recorded_at='2026-10-13T08:00:00+08:00')
        self.assertEqual(fingerprint(first),fingerprint(retry))
