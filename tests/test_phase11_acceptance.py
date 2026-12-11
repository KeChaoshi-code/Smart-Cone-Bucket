"""Final demo evidence and real ASGI failure handling; no TCP or database proof."""
from contextlib import redirect_stderr, redirect_stdout
import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
sys.path.insert(0,str(ROOT/'scripts'))
import httpx
from sqlalchemy.exc import OperationalError
from app.api.dependencies import current_user
from app.db.session import get_db
from app.main import app
from app.realtime.hub import hub
from simulate_cones import Demo
import simulate_triangle


class DemoEvidenceTests(unittest.TestCase):
    def demo(self):
        return Demo('http://127.0.0.1:8000',MagicMock(),MagicMock(),lambda query:query,'unit-test-web-token')

    def test_alarm_before_operation_notification_is_available_for_verification(self):
        demo=self.demo()
        operation={'id':1,'revision':2,'operation_status':'active'}
        alarm={'id':3,'revision':1,'status':'open'}
        demo.op=operation
        demo.observer.recv.side_effect=[
            '{"type":"alarm_created","data":{"alarm":{"id":3,"revision":1,"status":"open"}}}',
            '{"type":"cone_operation_updated","data":{"cone_operation":{"id":1,"revision":2,"operation_status":"active"}}}',
        ]
        self.assertEqual(demo.wait('cone_operation_updated',lambda data:data.get('cone_operation')==operation),{'cone_operation':operation})
        self.assertEqual(demo.wait('alarm_created',lambda data:data.get('alarm')==alarm),{'alarm':alarm})
        self.assertEqual(demo.observer.recv.call_count,2)
        self.assertEqual(demo.pending_alarms,[])

    def test_event_already_closed_stops_before_any_new_write(self):
        demo=self.demo();demo.request=MagicMock(return_value={'event_status':'closed'})
        demo.connection.scalar.return_value='closed'
        with self.assertRaises(ValueError): demo.close_event(4)
        demo.request.assert_called_once_with('events/4')

    def test_explicit_event_closure_checks_broadcast_database_and_history(self):
        demo=self.demo()
        closing={'id':4,'event_status':'closing'};closed={'id':4,'event_status':'closed'}
        demo.request=MagicMock(side_effect=[{'id':4,'event_status':'active'},closing,closed])
        demo.wait=MagicMock(side_effect=[{'event':closing},{'event':closed}])
        demo.connection.scalar.return_value='active'
        demo.connection.execute.return_value.one.side_effect=[('closing',False),('closed',True)]
        demo.connection.scalars.return_value=['created','activate','request-close','close']
        with redirect_stdout(io.StringIO()): demo.close_event(4)
        self.assertEqual([call.args[0] for call in demo.request.call_args_list],['events/4','events/4/request-close','events/4/close'])
        self.assertEqual(demo.connection.execute.call_count,2)

    def test_wrong_alarm_database_evidence_cannot_report_pass(self):
        demo=self.demo();demo.op={'id':2,'event_id':4}
        row={'id':3,'revision':1,'status':'open','cone_operation_id':2}
        demo.request=MagicMock(return_value=[row]);demo.wait=MagicMock(return_value={'alarm':row})
        demo.connection.execute.return_value.one.return_value=('resolved',1,5,2,4)
        with self.assertRaises(ValueError): demo.verify_alarm(({'id':5},'fixture-token'),'cone_tilted','open')

    def test_master_and_slave_reports_keep_role_specific_measurements_separate(self):
        demo=self.demo()
        demo.op={'id':2,'members':[{'device_id':1,'role':'master','sequence_no':0,'revision':1},
                                  {'device_id':2,'role':'slave','sequence_no':1,'revision':1,'effective_follow_spacing_m':1.5}]}
        demo.request=MagicMock();demo.observed_operation=MagicMock()
        demo.status(({'id':1,'device_code':'Master'},'master-fixture'),'following')
        master=demo.request.call_args.args[1]
        self.assertEqual(master['control_mode'],'manual_app')
        self.assertEqual(master['control_link_status'],'connected')
        self.assertNotIn('actual_follow_spacing_m',master)
        demo.status(({'id':2,'device_code':'Slave'},'slave-fixture'),'following',actual_spacing=1.7)
        slave=demo.request.call_args.args[1]
        self.assertEqual(slave['actual_follow_spacing_m'],1.7)
        self.assertEqual(slave['follow_link_status'],'connected')
        self.assertNotIn('control_mode',slave)

    def test_triangle_event_closure_requires_a_verified_new_task(self):
        with redirect_stderr(io.StringIO()),self.assertRaises(SystemExit) as caught:
            simulate_triangle.main(['--close-event'])
        self.assertEqual(caught.exception.code,2)

    def test_triangle_wrong_service_stops_before_credentials_and_demo_writes(self):
        with patch.object(simulate_triangle.sys,'prefix','/envs/riskplatform'), \
             patch.object(simulate_triangle,'check_health',side_effect=RuntimeError('private-fixture')), \
             patch.object(simulate_triangle,'getpass') as password, \
             patch.object(simulate_triangle,'local_http') as transport:
            with self.assertRaises(SystemExit) as caught:
                simulate_triangle.main(['--prepare','--verify','--task','--close-event'])
        password.assert_not_called();transport.assert_not_called()
        self.assertNotIn('private-fixture',str(caught.exception))

    def test_triangle_verification_rejects_remote_origin_without_sending_credentials(self):
        with patch.object(simulate_triangle,'getpass') as password,patch.object(simulate_triangle,'local_http') as transport,redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                simulate_triangle.main(['--verify','--prepare','--base-url','http://example.com'])
        self.assertEqual(caught.exception.code,2)
        password.assert_not_called();transport.assert_not_called()

    def test_history_pagination_keeps_initial_event_evidence(self):
        demo=self.demo();demo.request=MagicMock(side_effect=[[{'type':'cone_member'}]*200,[{'type':'event'}]])
        rows=demo.all_rows('events/4/timeline')
        self.assertEqual(len(rows),201);self.assertEqual(rows[-1]['type'],'event')
        self.assertEqual(demo.request.call_args.args[0],'events/4/timeline?limit=200&offset=200')


class DatabaseFailureResponseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        previous=app.dependency_overrides.copy()
        self.addCleanup(lambda:(app.dependency_overrides.clear(),app.dependency_overrides.update(previous)))
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=False),base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)
        # Keep in-process worker callbacks progressing when the execution
        # sandbox suppresses thread wakeup sockets. No listener is created.
        async def pulse():
            while True: await asyncio.sleep(.01)
        self.pulse=asyncio.create_task(pulse())
        self.failure=OperationalError('private-fixture-sql',{'password':'private-fixture-password'},RuntimeError('private-fixture-driver'))

    async def asyncTearDown(self):
        self.pulse.cancel()
        await asyncio.gather(self.pulse,return_exceptions=True)

    def check_failure(self,response):
        self.assertEqual(response.status_code,503)
        self.assertEqual(response.json()['error']['code'],'DATABASE_UNAVAILABLE')
        self.assertNotIn('private-fixture',response.text)

    async def test_real_app_database_dependency_failure_returns_503(self):
        def unavailable(): raise self.failure
        app.dependency_overrides[get_db]=unavailable
        self.check_failure(await asyncio.wait_for(self.client.get('/api/v1/auth/setup'),3))

    async def test_failed_event_write_returns_503_without_success_broadcast(self):
        app.dependency_overrides[get_db]=lambda:MagicMock()
        app.dependency_overrides[current_user]=lambda:SimpleNamespace(id=1,role='admin',enabled=True)
        before=hub.sequence
        with patch('app.api.routes.transition_event',side_effect=self.failure),patch('app.api.routes.hub.publish') as publish:
            self.check_failure(await asyncio.wait_for(self.client.post('/api/v1/events/1/request-close',json={}),3))
            publish.assert_not_called()
        self.assertEqual(hub.sequence,before)
