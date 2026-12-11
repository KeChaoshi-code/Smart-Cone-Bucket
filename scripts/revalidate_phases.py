"""Run native database/API acceptance through Phase 8 without displaying connection secrets.

Run from project root in Conda riskplatform. Uses existing migrations and
rollback-based integration fixtures; never recreates or downgrades the schema.
"""

from contextlib import redirect_stdout, redirect_stderr
import io
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))


def main() -> int:
    secret_values = []
    try:
        from app.core.config import get_database_url, get_setting
        url = get_database_url()
        secret_values = [url.render_as_string(hide_password=False), url.password or "", get_setting("SECRET_KEY")]
        if (url.host, url.port, url.database, url.username) != ("127.0.0.1", 5433, "risk_incident", "risk_user"):
            print("BLOCKED: DATABASE_URL must target 127.0.0.1:5433 / risk_incident / risk_user; edit root .env locally.")
            return 1
        if sys.version_info[:2] != (3, 11) or Path(sys.prefix).name != "riskplatform":
            print("BLOCKED: activate Conda riskplatform (Python 3.11).")
            return 1
        from sqlalchemy import text
        from app.db.session import get_engine
        with get_engine().connect() as connection:
            if connection.scalar(text("SELECT 1")) != 1:
                raise ValueError("Connection probe failed")
            if connection.scalar(text("SELECT current_database()")) != "risk_incident" or connection.scalar(text("SELECT current_user")) != "risk_user":
                raise ValueError("Database identity mismatch")
            print("PostgreSQL:", connection.scalar(text("SHOW server_version")))
            print("PostGIS:", connection.scalar(text("SELECT PostGIS_Version()")))
        from alembic import command
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        from alembic.runtime.migration import MigrationContext
        config = Config(str(ROOT / "backend/alembic.ini"))
        command.upgrade(config, "head")
        print("Alembic upgrade: PASS")
        with get_engine().connect() as connection:
            heads = MigrationContext.configure(connection).get_current_heads()
        expected = ScriptDirectory.from_config(config).get_heads()
        if set(heads) != set(expected):
            raise ValueError("Migration head mismatch")
        print("Alembic current/head:", ", ".join(heads))
        command.check(config)
        from verify_database import main as verify_database
        verify_database()
        from app.core.security import signing_key
        signing_key()
        os.environ["TEST_DATABASE_URL"] = url.render_as_string(hide_password=False)
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
            result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
        rendered = output.getvalue()
        for secret in sorted(filter(None, secret_values), key=len, reverse=True):
            rendered = rendered.replace(secret, "[REDACTED]")
        print(rendered, end="")
        print(f"Tests: {result.testsRun}, failures={len(result.failures)}, errors={len(result.errors)}, skipped={len(result.skipped)}")
        if not result.wasSuccessful() or result.skipped:
            print("Backend acceptance: NOT PASS; all required live tests must run.")
            return 1
        print('Device registration / App binding and directed routing: PASS (all required binding, API and PostgreSQL tests executed).')
        print("Phase 2: PASS\nPhase 3: PASS\nPhase 6 backend checks: PASS\nPhase 7 backend checks: PASS\nPhase 8 backend checks: PASS (alarms, history, timeline, audit, migration and real API/PostGIS tests).\nPhase 11 backend regression: PASS (all discovered tests executed without skips).\nPhase 11: authenticated A/B runtime simulation, browser and actual App/device evidence still required; see docs/TESTING.md")
        return 0
    except (Exception, SystemExit) as error:
        # Never render raw driver errors or credentials in exception reprs.
        print(f"Backend acceptance: NOT PASS ({type(error).__name__}); check the local configuration, dependencies and database availability.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
