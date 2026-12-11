"""Real crypto, schema and state-rule tests; no simulated database."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" if (ROOT / "backend").is_dir() else ROOT))
try:
    import jwt
    from pydantic import ValidationError
    from app.core.security import create_access_token, decode_access_token, hash_password, new_device_token, verify_device_token, verify_password
    from app.schemas.api import DevicePatch, EventCreate, EventPatch, PositionReport, StatusReport
    from app.services.event_rules import TRANSITIONS, next_status
except ModuleNotFoundError as error:
    raise unittest.SkipTest(f"Security/schema dependency missing: {error.name}") from None


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {"SECRET_KEY": secrets.token_hex(32)})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_salted_password_hash_and_wrong_password(self):
        password = secrets.token_urlsafe(24)
        first, second = hash_password(password), hash_password(password)
        self.assertNotEqual(first, second)
        self.assertNotIn(password, first)
        self.assertTrue(verify_password(password, first))
        self.assertFalse(verify_password(password + "wrong", first))
        self.assertFalse(verify_password(password, "malformed-hash"))

    def test_web_token_signature_and_device_separation(self):
        token = create_access_token(42)
        self.assertEqual(decode_access_token(token), 42)
        parts = token.split(".")
        parts[2] = ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
        with self.assertRaises(jwt.InvalidTokenError):
            decode_access_token(".".join(parts))
        device_token, digest = new_device_token()
        self.assertTrue(verify_device_token(device_token, digest))
        self.assertFalse(verify_device_token(token, digest))
        self.assertFalse(verify_device_token(device_token, None))
        with self.assertRaises(jwt.InvalidTokenError):
            decode_access_token(device_token)

    def test_expired_wrong_audience_and_missing_claims(self):
        claims = jwt.decode(create_access_token(42), options={"verify_signature": False})
        invalid_cases = [
            {**claims, "exp": int((datetime.now(timezone.utc) - timedelta(seconds=5)).timestamp())},
            {**claims, "aud": "devices"},
            {key: value for key, value in claims.items() if key != "exp"},
        ]
        for invalid in invalid_cases:
            with self.assertRaises(jwt.InvalidTokenError):
                decode_access_token(jwt.encode(invalid, os.environ["SECRET_KEY"], algorithm="HS256"))

    def test_signing_key_has_no_default(self):
        with patch.dict(os.environ, {"SECRET_KEY": ""}):
            with self.assertRaises(ValueError):
                create_access_token(1)


class SchemaAndRuleTests(unittest.TestCase):
    def test_invalidation_is_terminal_and_unknown_actions_rejected(self):
        for state in ["pending", "active", "closing"]:
            self.assertEqual(next_status(state, "invalidate"), "invalid")
        for state in ["closed", "invalid"]:
            with self.assertRaises(ValueError):
                next_status(state, "invalidate")
        with self.assertRaises(ValueError):
            next_status("pending", "unknown-action")

    def position(self, **changes):
        return {"latitude": 39.9, "longitude": 116.4, "recorded_at": "2026-10-12T08:00:00Z", **changes}

    def test_coordinate_finite_bounds_and_timezone(self):
        self.assertIsNotNone(PositionReport(**self.position()).recorded_at.tzinfo)
        for changes in [{"latitude": 91}, {"longitude": -181}, {"latitude": True}, {"longitude": "116.4"}, {"latitude": float("nan")}, {"longitude": float("inf")}, {"heading": 360}, {"speed": -1}, {"recorded_at": "2026-10-12T08:00:00"}]:
            with self.assertRaises(ValidationError):
                PositionReport(**self.position(**changes))

    def test_patch_and_status_cannot_bypass_state_or_identity(self):
        for data in [{}, {"enabled": None}, {"device_type": "slave_cone"}]:
            with self.assertRaises(ValidationError):
                DevicePatch(**data)
        for data in [{}, {"event_status": "closed"}, {"latitude": 39.9}, {"title": None}]:
            with self.assertRaises(ValidationError):
                EventPatch(**data)
        with self.assertRaises(ValidationError):
            StatusReport(battery=101)
        with self.assertRaises(ValidationError):
            StatusReport(online_status="online")

    def test_event_creation_cannot_set_initial_state(self):
        values = {"event_code": "Test-1", "event_type": "vehicle_breakdown", "title": "测试事件", "latitude": 39.9, "longitude": 116.4}
        EventCreate(**values)
        with self.assertRaises(ValidationError):
            EventCreate(**values, event_status="closed")

    def test_all_valid_and_invalid_event_transitions(self):
        for action, (required, target) in TRANSITIONS.items():
            self.assertEqual(next_status(required, action), target)
            for state in ["pending", "active", "closing", "closed", "invalid"]:
                if state != required:
                    with self.assertRaises(ValueError):
                        next_status(state, action)


class SecretUpgradeTests(unittest.TestCase):
    def test_upgrade_preserves_database_values_and_key(self):
        script_source = ROOT / "scripts/ensure_auth_secret.py"
        if not script_source.exists():
            self.skipTest("Host-only environment tool not shipped in runtime image")
        with tempfile.TemporaryDirectory(prefix="risk-phase3-env-") as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            script = root / "scripts/ensure_auth_secret.py"
            shutil.copyfile(script_source, script)
            original = "POSTGRES_PASSWORD=" + secrets.token_hex(32) + "\nDATABASE_URL=placeholder\n"
            path = root / ".env"
            path.write_text(original)
            first = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
            self.assertEqual(first.returncode, 0)
            generated = path.read_text()
            self.assertTrue(generated.startswith(original))
            key = generated.split("SECRET_KEY=", 1)[1].strip()
            self.assertEqual(len(key), 64)
            self.assertNotIn(key, first.stdout + first.stderr)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            second = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
            self.assertEqual(second.returncode, 0)
            self.assertEqual(path.read_text(), generated)


if __name__ == "__main__":
    unittest.main()
