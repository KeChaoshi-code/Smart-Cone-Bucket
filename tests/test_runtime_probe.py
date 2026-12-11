"""Guard runtime probes against wrong services and accidentally exposing secrets."""

import argparse
import asyncio
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "backend"))
import verify_runtime as probe


class RuntimeProbeTests(unittest.TestCase):
    def test_origins_reject_credentials_remote_hosts_and_bad_ports_without_echo(self):
        for value in ["http://user:fixture-private@127.0.0.1:8000", "http://example.com", "http://127.0.0.1:99999",
                      "http://localhost?token=fixture-private", "http://localhost/path", "file:///tmp/private"]:
            with self.assertRaises(argparse.ArgumentTypeError) as caught:
                probe.local_origin(value)
            self.assertNotIn("fixture-private", str(caught.exception))
        self.assertEqual(probe.local_origin("http://[::1]:8000/"), "http://[::1]:8000")

    def test_wrong_port_service_and_html_api_response_are_rejected(self):
        with patch.object(probe, "read", return_value=(200, "application/json", b'{"status":"ok","service":"other-app"}')):
            with self.assertRaises(probe.ProbeError): probe.check_health("http://localhost:8000")
        with patch.object(probe, "read", return_value=(200, "text/html", b'<div id="app">Another project</div>')):
            with self.assertRaises(probe.ProbeError): probe.check_page("http://localhost:5173", "/")
            with self.assertRaises(probe.ProbeError): probe.document("http://localhost:5173", "/api/v1/auth/setup")

    def test_health_contract_uses_the_real_asgi_app_without_database(self):
        import httpx
        from app.main import app
        async def request():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.get("/health")
        response = asyncio.run(request())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "service": "risk-incident-platform"})

    def test_valid_probe_runs_all_checks_and_does_not_print_setup_secrets(self):
        calls = []
        def read(origin, path):
            calls.append((origin, path))
            if path == "/health": return 200, "application/json", b'{"status":"ok","service":"risk-incident-platform"}'
            if path == "/api/v1/auth/setup":
                return 200, "application/json", json.dumps({"initialization_required": True, "setup_available": True,
                    "password_min_length": 5, "csrf_token": "fixture-private"}).encode()
            if path == "/api/v1/devices": return 401, "application/json", b'{}'
            return 200, "text/html", '<title>智警领航</title><div id="app"></div>'.encode()
        output = io.StringIO()
        with patch.object(probe, "read", side_effect=read), patch.object(probe, "check_websocket") as ws, redirect_stdout(output):
            self.assertEqual(probe.main([]), 0)
        self.assertIn(("http://127.0.0.1:8080", "/map"), calls)
        ws.assert_called_once_with("http://127.0.0.1:8080")
        self.assertNotIn("fixture-private", output.getvalue())

    def test_transport_failure_never_prints_exception_values(self):
        output = io.StringIO()
        with patch.object(probe, "check_health", side_effect=RuntimeError("fixture-private")), redirect_stdout(output):
            self.assertEqual(probe.main([]), 1)
        self.assertIn("RuntimeError", output.getvalue())
        self.assertNotIn("fixture-private", output.getvalue())
