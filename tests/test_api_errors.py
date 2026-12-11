"""Real ASGI error handling; no database and no TCP listener."""

import asyncio
from pathlib import Path
import secrets
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" if (ROOT / "backend").is_dir() else ROOT))
try:
    from fastapi import FastAPI
    import httpx
    from app.core.errors import APIError, register_errors, register_database_errors
    from app.schemas.api import Login
except ModuleNotFoundError as error:
    raise unittest.SkipTest(f"ASGI test dependency missing: {error.name}") from None


class ErrorResponseTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        register_errors(self.app)
        register_database_errors(self.app)
        self.secret = secrets.token_urlsafe(32)

        @self.app.post("/validate")
        async def validate(data: Login):
            return {"ok": True}

        @self.app.get("/unauthorized")
        async def unauthorized():
            raise APIError(401, "AUTH_REQUIRED", "需要登录")

        @self.app.get("/broken")
        async def broken():
            raise RuntimeError(self.secret)

        @self.app.get('/pool-timeout')
        async def pool_timeout():
            from sqlalchemy.exc import TimeoutError
            raise TimeoutError(self.secret)

    def request(self, method, path, **kwargs):
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False), base_url="http://test") as client:
                return await client.request(method, path, **kwargs)
        return asyncio.run(run())

    def test_validation_does_not_echo_input(self):
        result = self.request("POST", "/validate", json={"username": "tester", "password": self.secret, "extra": self.secret})
        self.assertEqual(result.status_code, 422)
        self.assertEqual(result.json()["error"]["code"], "VALIDATION_ERROR")
        self.assertNotIn(self.secret, result.text)
        self.assertNotIn("input", result.text)

    def test_unauthorized_and_unknown_route(self):
        result = self.request("GET", "/unauthorized")
        self.assertEqual(result.status_code, 401)
        self.assertEqual(result.headers["www-authenticate"], "Bearer")
        self.assertEqual(self.request("GET", "/missing").json()["error"]["code"], "HTTP_404")

    def test_unexpected_error_is_generic(self):
        result = self.request("GET", "/broken")
        self.assertEqual(result.status_code, 500)
        self.assertEqual(result.json()["error"]["code"], "INTERNAL_ERROR")
        self.assertNotIn(self.secret, result.text)

    def test_pool_exhaustion_is_retryable_and_does_not_disclose_details(self):
        result = self.request('GET', '/pool-timeout')
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json()['error']['code'], 'DATABASE_UNAVAILABLE')
        self.assertNotIn(self.secret, result.text)


if __name__ == "__main__":
    unittest.main()
