"""Seed target safety checks; no database connection or secrets."""
import importlib.util
from pathlib import Path
import unittest
from importlib.metadata import version, PackageNotFoundError
try:
    version('SQLAlchemy')
except PackageNotFoundError:
    raise unittest.SkipTest('SQLAlchemy required to validate PostgreSQL URL') from None
SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/seed_phase4.py'


@unittest.skipUnless(SCRIPT.exists(), 'Host-only Phase 4 seed not shipped in runtime image')
class SeedSafetyTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('phase4_seed', SCRIPT)
        self.seed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.seed)

    def test_rejects_business_database_even_with_valid_postgres_url(self):
        with self.assertRaises(ValueError):
            self.seed.seed_url('postgresql+psycopg://risk_user:fixture@127.0.0.1:5433/risk_incident')

    def test_requires_named_isolated_postgis_database_on_loopback(self):
        url = self.seed.seed_url('postgresql+psycopg://risk_user:fixture@127.0.0.1:5433/risk_incident_dev')
        self.assertEqual(url.database, 'risk_incident_dev')
        for raw in ['sqlite:///risk_incident_dev', 'postgresql+psycopg://remote/risk_incident_dev', 'postgresql+psycopg://127.0.0.1/arbitrary', 'invalid']:
            with self.assertRaises(ValueError):
                self.seed.seed_url(raw)

    def test_cleanup_with_external_task_reference_performs_no_deletes(self):
        from unittest.mock import MagicMock
        session = MagicMock()
        session.scalar.side_effect = [None, 123]
        with self.assertRaises(self.seed.SeedConflict): self.seed.clear_demo(session)
        session.execute.assert_not_called()

    def test_cleanup_with_cone_reference_performs_no_deletes(self):
        from unittest.mock import MagicMock
        session = MagicMock(); session.scalar.return_value = 123
        with self.assertRaises(self.seed.SeedConflict): self.seed.clear_demo(session)
        session.execute.assert_not_called()

    def test_cleanup_with_alarm_or_audit_reference_performs_no_deletes(self):
        from unittest.mock import MagicMock
        for values in [[None,None,123],[None,None,None,123]]:
            session=MagicMock();session.scalar.side_effect=values
            with self.assertRaises(self.seed.SeedConflict): self.seed.clear_demo(session)
            session.execute.assert_not_called()

    def test_cleanup_preserves_active_and_inactive_binding_history_before_any_delete(self):
        from unittest.mock import MagicMock
        from sqlalchemy.dialects import postgresql
        session=MagicMock();session.scalar.side_effect=[None,None,None,None,123]
        with self.assertRaisesRegex(self.seed.SeedConflict,'binding history'):
            self.seed.clear_demo(session)
        session.execute.assert_not_called()
        query=str(session.scalar.call_args.args[0].compile(dialect=postgresql.dialect()))
        self.assertIn('device_bindings.device_id',query)
        self.assertIn('device_bindings.user_id',query)
        self.assertNotIn('binding_status',query)
