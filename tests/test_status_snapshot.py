import asyncio
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
import httpx
from sqlalchemy.dialects import postgresql
from app.main import app
from app.api.dependencies import Reader
from app.db.session import get_db
from app.services.status_snapshot import status_snapshot,status_snapshot_query
from app.services.serializers import STATUS_FIELDS

class SnapshotTests(unittest.TestCase):
    def test_bulk_query_converts_spatial_data_in_same_query_and_selects_only_public_fields(self):
        compiled=status_snapshot_query(20,40).compile(dialect=postgresql.dialect())
        sql=str(compiled)
        self.assertIn('ST_AsGeoJSON',sql);self.assertIn('ORDER BY device_status.device_id',sql)
        for private in ['password_hash','device_token_hash','username']:
            self.assertNotIn(private,sql)
        self.assertIn(20,compiled.params.values());self.assertIn(40,compiled.params.values())

    def test_serializing_nullable_and_valid_locations_issues_one_query(self):
        class Result:
            def mappings(self):return [{'device_id':1,'current_position':'{"type":"Point","coordinates":[106.5,29.5]}'},{'device_id':2,'current_position':None}]
        class DB:
            calls=0
            def execute(self,query):self.calls+=1;return Result()
        db=DB();rows=status_snapshot(db,20,0)
        self.assertEqual(db.calls,1);self.assertEqual(rows[0]['current_position']['coordinates'],[106.5,29.5]);self.assertIsNone(rows[1]['current_position'])

class SnapshotHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async def pulse():
            while True:await asyncio.sleep(.01)
        self.pulse=asyncio.create_task(pulse())
        self.overrides=app.dependency_overrides.copy()

    async def asyncTearDown(self):
        app.dependency_overrides.clear();app.dependency_overrides.update(self.overrides)
        self.pulse.cancel();await asyncio.gather(self.pulse,return_exceptions=True)

    async def test_requires_web_login(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            result=await asyncio.wait_for(client.get('/api/v1/device-statuses'),5)
            self.assertEqual(result.status_code,401)

    async def test_public_response_and_page_validation(self):
        fixture={name:None for name in STATUS_FIELDS}
        fixture.update(device_id=17,online_status='unknown',work_status='standby',health_status='unknown',warning_state='unknown',updated_at=datetime.now(timezone.utc),current_position='{"type":"Point","coordinates":[106.5,29.5]}')
        class Result:
            def mappings(self):return [fixture]
        class DB:
            def execute(self,query):return Result()
        app.dependency_overrides[get_db]=lambda:DB()
        app.dependency_overrides[Reader.__metadata__[0].dependency]=lambda:object()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            result=await asyncio.wait_for(client.get('/api/v1/device-statuses?limit=20&offset=40'),5)
            self.assertEqual(result.status_code,200)
            self.assertEqual(set(result.json()[0]),set(STATUS_FIELDS)|{'current_position'})
            self.assertEqual(result.json()[0]['current_position']['coordinates'],[106.5,29.5])
            result=await asyncio.wait_for(client.get('/api/v1/device-statuses?limit=201'),5)
            self.assertEqual(result.status_code,422)
