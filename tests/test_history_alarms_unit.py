"""Pure rules, transaction publication and contract checks; no fake live DB PASS."""
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
import os
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from pydantic import ValidationError
from sqlalchemy.orm import Session
from sqlalchemy.dialects import postgresql
from app.main import app
from app.schemas.cones import ConeStatus
from app.schemas.history import AlarmReport,AlarmAction
from app.services.alarm_rules import observations,Policy,policy
from app.services.alarms import aggregate,public_alarm
from app.services.audit import safe
from app.services.history import timeline_query
from app.services.cones import fingerprint
import hashlib
import json


class AlarmRuleTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc)
        self.device=SimpleNamespace(id=1,device_type='triangle')
        self.status=SimpleNamespace(last_heartbeat_at=self.now,battery=80,position_recorded_at=self.now,
                                    position_accuracy=0.5,health_status='normal',warning_state='none')

    def rules(self,member=None,task=None):
        return {row.alarm_type:row for row in observations(self.device,self.status,member,task,now=self.now)}

    def test_battery_trigger_hysteresis_unknown_and_recovery(self):
        for battery,expected in [(19,True),(20,None),(24,None),(25,False),(None,None)]:
            with self.subTest(battery=battery):
                self.status.battery=battery
                self.assertIs(self.rules()['low_battery'].active,expected)

    def test_offline_is_server_heartbeat_and_never_local_control_loss(self):
        self.device.device_type='master_cone'
        self.status.last_heartbeat_at=self.now-timedelta(seconds=121)
        rules=self.rules()
        self.assertTrue(rules['master_cone_offline'].active)
        self.assertNotIn('master_control_link_lost',rules)
        self.status.last_heartbeat_at=self.now
        self.assertFalse(self.rules()['master_cone_offline'].active)

    def test_initial_missing_position_unknown_and_old_position_abnormal(self):
        self.status.position_recorded_at=None
        self.assertIsNone(self.rules()['position_abnormal'].active)
        self.status.position_recorded_at=self.now-timedelta(seconds=121)
        self.assertTrue(self.rules()['position_abnormal'].active)
        self.status.position_recorded_at=self.now;self.status.position_accuracy=11
        self.assertTrue(self.rules()['position_abnormal'].active)
        self.status.position_accuracy=None
        self.assertIsNone(self.rules()['position_abnormal'].active)

    def member(self,role='slave'):
        return SimpleNamespace(role=role,report_recorded_at=self.now,report_received_at=self.now,
                               device_operation_status='following',control_link_status='connected',follow_link_status='connected',
                               actual_follow_spacing_m=1.5,effective_follow_spacing_m=1.5)

    def test_tilt_displacement_follow_loss_and_restoration(self):
        self.device.device_type='slave_cone';member=self.member()
        for state,kind in [('tilted','cone_tilted'),('displaced','cone_displaced'),('follow_lost','slave_follow_lost')]:
            member.device_operation_status=state
            row=next(row for row in observations(self.device,self.status,member,now=self.now) if row.alarm_type==kind and row.source=='member')
            self.assertTrue(row.active)
        member.device_operation_status='following'
        self.assertFalse(next(row for row in observations(self.device,self.status,member,now=self.now) if row.alarm_type=='cone_tilted').active)

    def test_control_link_loss_requires_measured_master_link(self):
        self.device.device_type='master_cone';member=self.member('master');member.control_link_status='lost'
        self.assertTrue(self.rules(member)['master_control_link_lost'].active)
        member.control_link_status='unknown'
        self.assertIsNone(self.rules(member)['master_control_link_lost'].active)

    def test_spacing_uses_actual_measurement_and_valid_sample(self):
        self.device.device_type='slave_cone';member=self.member();member.actual_follow_spacing_m=3
        self.assertTrue(self.rules(member)['follow_distance_abnormal'].active)
        member.actual_follow_spacing_m=None
        self.assertIsNone(self.rules(member)['follow_distance_abnormal'].active)
        member.actual_follow_spacing_m=1.5;member.report_recorded_at=self.now-timedelta(seconds=121)
        self.assertIsNone(self.rules(member)['follow_distance_abnormal'].active)

    def test_triangle_failure_and_return_failure_are_distinct(self):
        task=SimpleNamespace(task_status='failed',completed_at=self.now,return_requested_at=self.now)
        self.assertTrue(self.rules(task=task)['triangle_task_failed'].active)
        self.assertTrue(self.rules(task=task)['triangle_return_failed'].active)

    def test_multiple_sources_cannot_be_cleared_by_unrelated_normal_frame(self):
        self.assertTrue(aggregate({'device-report':{'active':True},'member':{'active':False}}))
        self.assertIsNone(aggregate({'device-report':{'active':None},'member':{'active':False}}))
        self.assertFalse(aggregate({'device-report':{'active':False}}))

    def test_invalid_configuration_is_rejected_without_value_echo(self):
        with patch.dict(os.environ,{'ALARM_FOLLOW_TOLERANCE_M':'nan'}):
            with self.assertRaises(ValueError) as caught: policy()
        self.assertNotIn('nan',str(caught.exception))


class AlarmContractTests(unittest.TestCase):
    def test_input_rejects_extra_identity_missing_timezone_and_nonbool(self):
        body={'sample_id':'Sample-1','alarm_type':'cone_tilted','active':True,'observed_at':'2026-10-13T00:00:00Z'}
        AlarmReport(**body)
        for change in [{'active':1},{'observed_at':'2026-10-13T00:00:00'},{'device_id':2},
                       {'cone_operation_id':1,'triangle_task_id':2}]:
            with self.assertRaises(ValidationError): AlarmReport(**{**body,**change})
        with self.assertRaises(ValidationError): AlarmAction(expected_revision=0)

    def test_cone_measurements_are_finite_and_defined(self):
        body={'operation_id':1,'expected_revision':1,'device_operation_status':'following','recorded_at':'2026-10-13T00:00:00Z'}
        ConeStatus(**body,control_mode='manual_app',control_link_status='connected')
        for value in [-1,float('nan'),float('inf')]:
            with self.assertRaises(ValidationError): ConeStatus(**body,actual_follow_spacing_m=value)

    def test_optional_measurements_preserve_pre_phase8_retry_fingerprints(self):
        data=ConeStatus(operation_id=1,expected_revision=1,device_operation_status='following',recorded_at='2026-10-13T00:00:00Z')
        legacy=data.model_dump(mode='json',exclude={'expected_revision','control_mode','control_link_status','follow_link_status','actual_follow_spacing_m'})
        legacy['recorded_at']=data.recorded_at.astimezone(timezone.utc).isoformat()
        expected=hashlib.sha256(json.dumps(legacy,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        self.assertEqual(fingerprint(data),expected)

    def test_audit_redacts_nested_secrets_and_known_credential_values(self):
        result=safe({'password':'private-fixture','nested':{'device_token':'rip_device_private-fixture','safe':'ok'},
                     'reason':'rip_device_fixturesecret postgresql+psycopg://user:private@localhost/db',
                     'fingerprint':'private-fixture'})
        self.assertNotIn('password',result);self.assertNotIn('fingerprint',result)
        self.assertEqual(result['nested'],{'safe':'ok'})
        self.assertNotIn('fixturesecret',result['reason']);self.assertNotIn('user:private',result['reason'])

    def test_notifications_wait_for_real_session_commit_and_rollback_discards(self):
        with patch('app.realtime.hub.hub.publish') as publish:
            with Session() as db:
                db.begin();db.info['alarm_notifications']={1:('alarm_created',{'id':1})}
                publish.assert_not_called();db.rollback();publish.assert_not_called()
                db.info['alarm_notifications']={1:('alarm_created',{'id':1})}
                db.commit();publish.assert_called_once_with('alarm_created',{'alarm':{'id':1}})

    def test_nested_savepoint_commit_does_not_publish_before_outer_commit(self):
        with Session() as db,patch('app.realtime.hub.hub.publish') as publish:
            db.begin()
            with db.begin_nested(): db.info['alarm_notifications']={1:('alarm_updated',{'id':1})}
            publish.assert_not_called();db.commit();publish.assert_called_once()

    def test_all_nine_new_contract_routes_have_typed_success_schema(self):
        schema=app.openapi()['paths']
        expected=[('/api/v1/alarms','get'),('/api/v1/alarms/{alarm_id}','get'),
                  *[(f'/api/v1/alarms/{{alarm_id}}/{action}','post') for action in ['acknowledge','resolve','close']],
                  ('/api/v1/device-ingest/{device_code}/alarms','post'),('/api/v1/events/{event_id}/timeline','get'),
                  ('/api/v1/triangle-tasks/{task_id}/history','get'),('/api/v1/operation-logs','get')]
        for path,method in expected:
            self.assertTrue(schema[path][method]['responses']['200']['content']['application/json']['schema'])
        # The original Web contracts plus port-debug and actual device gateway.
        self.assertEqual(sum(len(value) for value in schema.values()),103)
        self.assertEqual(schema['/api/v1/device-statuses']['get']['responses']['200']['content']['application/json']['schema']['type'],'array')

    def test_timeline_union_is_sql_bounded_source_projection(self):
        from sqlalchemy import select
        source=timeline_query(1)
        query=select(source).order_by(source.c.occurred_at,source.c.id).limit(10).offset(20)
        sql=str(query.compile(dialect=postgresql.dialect()))
        self.assertIn('UNION ALL',sql);self.assertIn('LIMIT',sql);self.assertIn('OFFSET',sql)
        self.assertIn('cone_operation_history',sql);self.assertIn('operation_logs',sql)

    def test_cloud_contains_no_motor_or_direction_routes(self):
        for path in app.openapi()['paths']:
            for fragment in ['/motor','/joystick','/turn-left','/turn-right','/forward','/backward','/emergency-stop']:
                self.assertNotIn(fragment,path)


class EvidenceTransitionTests(unittest.TestCase):
    def setUp(self):
        from app.models import Alarm
        self.now=datetime.now(timezone.utc)
        self.row=Alarm(id=1,device_id=1,condition_observed_at=self.now,status='open',revision=1,
                       details={'evidence':{'member':{'active':True,'observed_at':self.now.isoformat()}}})
        self.device=SimpleNamespace(id=1)
        self.db=SimpleNamespace(scalar=lambda query:self.row)

    def apply(self,active,source='member',seconds=1,strict=False):
        from app.services.alarms import apply_observation
        from app.services.alarm_rules import Observation
        with patch('app.services.alarms.record'),patch('app.services.alarms.queue'):
            return apply_observation(self.db,self.device,Observation('slave_follow_lost',active,source,self.now+timedelta(seconds=seconds),{}),strict=strict)

    def test_unknown_unreported_channel_does_not_block_existing_channel_recovery(self):
        self.apply(None,'follow-link')
        self.assertNotIn('follow-link',self.row.details['evidence'])
        self.apply(False)
        self.assertEqual(self.row.status,'resolved')

    def test_report_sources_have_independent_sampling_clocks(self):
        self.apply(True,'device-report',seconds=-1,strict=True)
        self.apply(False,'member')
        self.assertEqual(self.row.status,'open')
        self.apply(False,'device-report',seconds=0,strict=True)
        self.assertEqual(self.row.status,'resolved')

    def test_stale_same_source_does_not_clear_condition(self):
        from app.core.errors import APIError
        with self.assertRaises(APIError): self.apply(False,seconds=-1,strict=True)
        self.assertEqual(self.row.status,'open')

    def test_repeated_measurement_does_not_increment_revision(self):
        self.apply(True)
        self.assertEqual(self.row.revision,1)


class RejectedAuditTests(unittest.TestCase):
    def test_failed_request_rolls_back_before_safe_audit_commit(self):
        from fastapi import Request
        from unittest.mock import MagicMock,call
        from app.db.session import get_db
        from app.core.errors import APIError
        db=MagicMock();db.info={'actor':('web',1)}
        factory=MagicMock();factory.return_value.__enter__.return_value=db
        request=Request({'type':'http','route':SimpleNamespace(path='/api/v1/alarms/{alarm_id}/close')})
        with patch('app.db.session.get_session_factory',return_value=factory),patch('app.services.audit.record') as record:
            dependency=get_db(request);self.assertIs(next(dependency),db)
            with self.assertRaises(APIError): dependency.throw(APIError(409,'INVALID_ALARM_TRANSITION','private input excluded'))
            self.assertEqual(db.method_calls,[call.rollback(),call.commit()])
            self.assertEqual(record.call_args.kwargs['result'],'rejected')
            self.assertNotIn('private input',str(record.call_args))
