from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from pydantic import ValidationError
from geoalchemy2 import WKTElement
from app.schemas.api import EventCreate,EventPatch
from app.models import Event
from app.services.event_defaults import event_summary
from app.services.events import create_event,patch_event


class MemorySession:
    """Only exercises service defaults; never presented as a PostgreSQL integration test."""
    def __init__(self,event=None):self.event=event;self.added=[];self.commits=0
    def add(self,row):
        self.added.append(row)
        if row.id is None:row.id=len(self.added)
    def flush(self):pass
    def commit(self):self.commits+=1
    def refresh(self,row):pass
    def scalar(self,query):return self.event


class EventDefaultsTests(unittest.TestCase):
    def body(self,**overrides):return {'event_type':'traffic_accident','longitude':106.55,'latitude':29.56,**overrides}

    def test_create_requires_no_manual_code_or_title_and_generates_distinct_codes(self):
        values=[EventCreate(**self.body()) for _ in range(50)]
        self.assertEqual(len({value.event_code for value in values}),50)
        for value in values:
            self.assertRegex(value.event_code,r'^EVT-\d{8}-\d{6}-[A-F0-9]{16}$')
            self.assertLessEqual(len(value.event_code),64)
        self.assertIsNone(values[0].title)

    def test_service_persists_generated_summary_and_history_without_null_title(self):
        db=MemorySession()
        with patch('app.services.events.record'):
            event=create_event(db,EventCreate(**self.body(road_name='沪渝高速')))
        self.assertEqual(event.title,'交通事故 · 沪渝高速')
        self.assertTrue(event.event_code.startswith('EVT-'));self.assertEqual(event.event_status,'pending')
        self.assertEqual(db.commits,1);self.assertEqual(db.added[1].action,'created')

    def test_legacy_explicit_code_and_title_remain_accepted(self):
        db=MemorySession()
        with patch('app.services.events.record'):
            event=create_event(db,EventCreate(**self.body(event_code='Legacy-1',title='既有客户端标题')))
        self.assertEqual((event.event_code,event.title),('Legacy-1','既有客户端标题'))
        db.event=event
        with patch('app.services.events.record'):
            patch_event(db,event.id,EventPatch(road_name='新道路',title='旧客户端指定概况'))
        self.assertEqual(event.title,'旧客户端指定概况')

    def test_edit_road_or_type_updates_summary_but_preserves_code_and_coordinates(self):
        event=Event(id=17,event_code='Legacy-17',event_type='traffic_accident',title='旧概况',road_name='旧道路',event_status='pending')
        event.location=WKTElement('POINT(106.55 29.56)',srid=4326)
        db=MemorySession(event)
        with patch('app.services.events.record'):
            patch_event(db,17,EventPatch(event_type='road_maintenance',road_name='新道路'))
        self.assertEqual(event.title,'道路养护 · 新道路');self.assertEqual(event.event_code,'Legacy-17')
        self.assertEqual(event.location.data,'POINT(106.55 29.56)')
        with patch('app.services.events.record'):
            patch_event(db,17,EventPatch(description='新的说明'))
        self.assertEqual(event.title,'道路养护 · 新道路')

    def test_blank_or_null_explicit_codes_are_not_silently_generated(self):
        for code in ['',None,'invalid code']:
            with self.assertRaises(ValidationError):EventCreate(**self.body(event_code=code))
        with self.assertRaises(ValidationError):EventCreate(**self.body(title=' '))
        self.assertEqual(event_summary('vehicle_breakdown',None),'车辆故障')
        self.assertLessEqual(len(event_summary('traffic_accident','长'*200)),200)
