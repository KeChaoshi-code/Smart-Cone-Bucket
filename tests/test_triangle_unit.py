"""Phase 6 rules and input tests, without pretending to access PostGIS."""
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from pydantic import ValidationError
from app.schemas.triangle import TriangleCreate, TaskConfirmation
from app.services.triangle_rules import next_task_status
from app.services.triangle import transition_task

class TriangleRuleTests(unittest.TestCase):
    def test_normal_loop_and_terminal_states(self):
        status = 'created'
        for action, device, expected in [('start',False,'checking'),('deploying',True,'deploying'),('deployed',True,'deployed'),('request-return',False,'return_requested'),('returning',True,'returning'),('completed',True,'completed')]:
            status = next_task_status(status, action, device=device)
            self.assertEqual(status, expected)
        for terminal in ['completed','failed','rejected','aborted']:
            for action in ['start','request-return','deploying','deployed','returning','completed','paused','aborted','failed']:
                for device in [False,True]:
                    with self.assertRaises(ValueError): next_task_status(terminal, action, device=device)

    def test_illegal_shortcuts_and_auth_boundary(self):
        for status, action, device in [('created','deployed',True),('created','completed',True),('deployed','completed',True),('deploying','request-return',False),('checking','deployed',True),('return_requested','completed',True),('created','start',True),('deploying','deployed',False),('checking','unknown',True)]:
            with self.assertRaises(ValueError): next_task_status(status, action, device=device)
        self.assertEqual(next_task_status('checking','rejected',device=True), 'rejected')
        self.assertEqual(next_task_status('returning','paused',device=True), 'paused')
        self.assertEqual(next_task_status('paused','request-return'), 'return_requested')
        self.assertEqual(next_task_status('paused','failed',device=True), 'failed')

    def test_coordinate_and_exception_validation(self):
        valid = dict(task_code='Task-1',device_id=1,event_id=2,road_scene='breakdown',traffic_direction='north',target_distance_m=150,target_longitude=116.4,target_latitude=39.9)
        self.assertEqual(TriangleCreate(**valid).device_id, 1)
        for extra in [{'device_id':0},{'target_longitude':181.0},{'target_latitude':float('nan')},{'target_distance_m':float('inf')},{'task_status':'completed'},{'actual_longitude':0.0}]:
            with self.assertRaises(ValidationError): TriangleCreate(**{**valid,**extra})
        for state in ['deployed','completed']:
            with self.assertRaises(ValidationError): TaskConfirmation(state=state)
            TaskConfirmation(state=state,actual_longitude=116.4,actual_latitude=39.9)
        for state in ['rejected','paused','aborted','failed']:
            with self.assertRaises(ValidationError): TaskConfirmation(state=state)
            TaskConfirmation(state=state,failure_reason='设备本地确认异常')
        with self.assertRaises(ValidationError): TaskConfirmation(state='deploying',actual_longitude=0.0)

    def test_failed_task_commit_never_publishes(self):
        from app.api.triangle import confirm
        db = MagicMock(); task = MagicMock(task_status='returning')
        db.commit.side_effect = RuntimeError('Fixture failure')
        payload = TaskConfirmation(state='completed', actual_longitude=116.4, actual_latitude=39.9)
        with patch('app.services.triangle.lock_task', return_value=task), patch('app.api.triangle.hub.publish') as publish:
            with self.assertRaises(RuntimeError): confirm(1,payload,MagicMock(),db)
            publish.assert_not_called()
        self.assertEqual(task.task_status, 'completed')
        # This is a failed in-memory unit fixture, not a database rollback assertion.
        db.add.assert_not_called()

    def test_confirmation_retry_does_not_commit_and_stale_revision_is_rejected(self):
        from types import SimpleNamespace
        from app.core.errors import APIError
        task = SimpleNamespace(id=1,task_status='deploying',revision=3,failure_reason=None)
        db = MagicMock()
        with patch('app.services.triangle.lock_task',return_value=task):
            result,changed=transition_task(db,1,'deploying',device=SimpleNamespace(id=1),confirmation=TaskConfirmation(state='deploying',expected_revision=2))
            self.assertIs(result,task);self.assertFalse(changed);db.commit.assert_not_called()
            with self.assertRaises(APIError):
                transition_task(db,1,'deploying',device=SimpleNamespace(id=1),confirmation=TaskConfirmation(state='deploying',expected_revision=1))
            with self.assertRaises(APIError):
                transition_task(db,1,'deployed',device=SimpleNamespace(id=1),confirmation=TaskConfirmation(state='deployed',expected_revision=1,actual_longitude=116.4,actual_latitude=39.9))
        db.commit.assert_not_called()

    def test_simulator_route_is_closed_and_separates_task_state(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
        from simulate_triangle import reports
        route = list(reports(12,116.4,39.9))
        self.assertEqual(len(route),27)
        self.assertEqual(route[0][1:],route[-1][1:])
        self.assertEqual(route[-1][0],'returned')
