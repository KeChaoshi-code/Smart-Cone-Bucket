"""Run only the rollback-based real App/firmware/PostGIS chain regression."""
from pathlib import Path
import os
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


def main():
    try:
        from app.core.config import get_database_url
        from app.db.session import get_engine
        from sqlalchemy import text
        url = get_database_url()
        if (url.host, url.port, url.database, url.username) != ('127.0.0.1', 5433, 'risk_incident', 'risk_user'):
            print('BLOCKED: expected the configured native development database; no tests executed.')
            return 1
        with get_engine().connect() as connection:
            if connection.scalar(text('SELECT version_num FROM alembic_version')) != '0012_binding_secret':
                print('Run Alembic upgrade head before the business-chain regression.')
                return 1
        os.environ['TEST_DATABASE_URL'] = url.render_as_string(hide_password=False)
        suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern='test_gateway_integration.py')
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        if not result.wasSuccessful() or result.skipped:
            return 1
        print('PASS: App -> cloud -> firmware protocol -> App/Web, actual PostGIS, rollback fixtures.')
        print('This does not certify physical hardware or a real App build.')
        return 0
    except Exception as error:
        print(f'Business-chain verification failed ({type(error).__name__}); connection details withheld.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
