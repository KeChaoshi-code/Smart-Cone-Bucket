"""Parameterized event searches and HTTP validation; database is never mocked as a live PASS."""
import asyncio
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import httpx
from sqlalchemy.dialects import postgresql
from app.main import app
from app.db.session import get_db
from app.api.dependencies import Reader
from app.services.events import event_list_query


class EventSearchQueryTests(unittest.TestCase):
    def test_literal_wildcards_parameterized_and_status_combined(self):
        compiled = event_list_query('active', 'G50%_ 重庆').limit(20).offset(5).compile(dialect=postgresql.dialect())
        sql = str(compiled)
        self.assertNotIn('重庆', sql)
        self.assertNotIn('G50', sql)
        self.assertIn('events.event_status =', sql)
        self.assertIn('events.road_name ILIKE', sql)
        self.assertIn('events.description ILIKE', sql)
        self.assertIn('ORDER BY events.created_at DESC, events.id DESC', sql)
        self.assertIn('G50/%/_', compiled.params.values())
        self.assertIn('重庆', compiled.params.values())

    def test_blank_query_does_not_exclude_events_with_no_road_name(self):
        self.assertNotIn('WHERE', str(event_list_query(q='  ')))


class EventSearchHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async def pulse():
            while True:
                await asyncio.sleep(.01)
        self.ticker = asyncio.create_task(pulse())

    async def asyncTearDown(self):
        self.ticker.cancel()
        await asyncio.gather(self.ticker, return_exceptions=True)

    async def test_authenticated_search_preserves_pagination_and_rejects_oversized_input(self):
        queries = []
        class Database:
            def scalars(self, query):
                queries.append(query)
                return []
        original = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = lambda: Database()
        app.dependency_overrides[Reader.__metadata__[0].dependency] = lambda: object()
        async def pulse():
            while True:
                await asyncio.sleep(.01)
        ticker = asyncio.create_task(pulse())
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                result = await asyncio.wait_for(client.get('/api/v1/events', params={'q':'沪渝高速 服务区','event_status':'active','limit':10,'offset':20}), 5)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json(), [])
                params = queries[0].compile(dialect=postgresql.dialect()).params
                self.assertIn(10, params.values()); self.assertIn(20, params.values())
                result = await asyncio.wait_for(client.get('/api/v1/events', params={'q':'x'*121}), 5)
                self.assertEqual(result.status_code, 422)
                self.assertEqual(len(queries), 1)
        finally:
            app.dependency_overrides.clear(); app.dependency_overrides.update(original)
            ticker.cancel(); await asyncio.gather(ticker, return_exceptions=True)

    async def test_search_requires_web_authentication(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await asyncio.wait_for(client.get('/api/v1/events?q=重庆'), 5)
            self.assertEqual(result.status_code, 401)
