"""No-server tests of PostgreSQL DDL, configuration and migration generation."""

import io
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend" if (ROOT / "backend").is_dir() else ROOT
sys.path.insert(0, str(BACKEND))
try:
    for dependency in ["SQLAlchemy", "alembic", "GeoAlchemy2"]:
        version(dependency)
except PackageNotFoundError:
    raise unittest.SkipTest("SQLAlchemy/Alembic/GeoAlchemy2 must be installed for ORM tests") from None
try:
    from alembic import command
    from alembic.config import Config
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateTable
    from sqlalchemy.orm import configure_mappers
    from app.core.config import get_database_url
    from app.db.base import Base
    from app import models
except ModuleNotFoundError as error:
    raise unittest.SkipTest(f"Phase 2 dependencies unavailable: {error.name}") from None


class ModelTests(unittest.TestCase):
    def test_acceptance_rejects_wrong_target_without_echoing_credentials(self):
        script = ROOT / "scripts/revalidate_phases.py"
        if not script.is_file():
            self.skipTest("Host acceptance runner is not shipped in runtime image")
        environment = os.environ.copy()
        environment["DATABASE_URL"] = "postgresql+psycopg://fixture:never-print-this-fixture-password@wrong-target:5432/other"
        result = subprocess.run([sys.executable, str(script)], env=environment, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("BLOCKED", result.stdout)
        self.assertNotIn("never-print-this-fixture-password", result.stdout + result.stderr)

    def test_signing_key_uses_file_and_explicit_environment_override(self):
        import app.core.config as settings
        from app.core.security import signing_key
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            key = "fixture-signing-key-that-is-long-enough"
            env_file.write_text(f'SECRET_KEY="{key}"\n')
            with patch.object(settings, "ENV_FILE", env_file), patch.dict(os.environ, {}, clear=True):
                self.assertEqual(signing_key(), key)
                os.environ["SECRET_KEY"] = "override-signing-key-that-is-long-enough"
                self.assertEqual(signing_key(), os.environ["SECRET_KEY"])
                os.environ["SECRET_KEY"] = ""
                with self.assertRaises(ValueError):
                    signing_key()

    def test_root_env_fallback_and_process_precedence(self):
        import app.core.config as settings
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text('export DATABASE_URL="postgresql+psycopg://risk_user:fixture%40pass@127.0.0.1:5433/risk_incident" # local\n')
            with patch.object(settings, "ENV_FILE", env_file), patch.dict(os.environ, {}, clear=True):
                url = get_database_url()
                self.assertEqual(url.port, 5433)
                self.assertEqual(url.password, "fixture@pass")
                os.environ["DATABASE_URL"] = "postgresql+psycopg://localhost/environment_override"
                self.assertEqual(get_database_url().database, "environment_override")
                os.environ["DATABASE_URL"] = ""
                with self.assertRaises(ValueError):
                    get_database_url()

    def test_relationships_and_postgresql_ddl(self):
        configure_mappers()
        self.assertEqual(set(Base.metadata.tables), {"users", "devices", "device_status", "device_positions", "events", "event_history", "triangle_tasks", "cone_operations", "cone_operation_devices", "cone_operation_history", "alarms", "operation_logs", "device_bindings", "gateway_devices", "gateway_commands", "gateway_media", "gateway_uploads", "app_sessions", "app_records", "cooperation_plans"})
        self.assertFalse(models.Device.status.property.uselist)
        for table in Base.metadata.sorted_tables:
            self.assertIn("CREATE TABLE", str(CreateTable(table).compile(dialect=postgresql.dialect())))
        self.assertEqual(models.Event.__table__.c.location.type.srid, 4326)
        self.assertEqual(models.DevicePosition.__table__.c.position.type.geometry_type, "POINT")

    def test_connection_errors_do_not_expose_input(self):
        for raw in ["", "sqlite:///local.db", "postgresql+psycopg://localhost"]:
            with patch.dict(os.environ, {"DATABASE_URL": raw}):
                with self.assertRaises(ValueError) as caught:
                    get_database_url()
                if raw:
                    self.assertNotIn(raw, str(caught.exception))

    def test_migration_renders_extension_tables_and_single_spatial_indexes(self):
        output = io.StringIO()
        config = Config(str(BACKEND / "alembic.ini"), output_buffer=output)
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql+psycopg://localhost/risk_phase2_offline"}):
            command.upgrade(config, "head", sql=True)
        sql = output.getvalue()
        self.assertLess(sql.index("CREATE EXTENSION"), sql.index("CREATE TABLE users"))
        for table in Base.metadata.tables.values():
            self.assertIn(f"CREATE TABLE {table.name}", sql)
            for index in table.indexes:
                self.assertEqual(sql.count(f"CREATE {'UNIQUE ' if index.unique else ''}INDEX {index.name} "), 1)
            for constraint in table.constraints:
                if constraint.name:
                    self.assertIn(str(constraint.name), sql)
        self.assertNotIn("ck_users_ck_users", sql)
        self.assertIn("ADD COLUMN device_token_hash", sql)


if __name__ == "__main__":
    unittest.main()
