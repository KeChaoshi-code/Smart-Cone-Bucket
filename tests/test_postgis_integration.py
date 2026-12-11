"""Live checks on an explicitly supplied, migrated disposable test database.

Uses TEST_DATABASE_URL only. Every fixture write is rolled back.
"""

from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
import secrets
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" if (ROOT / "backend").is_dir() else ROOT))
try:
    for dependency in ["SQLAlchemy", "GeoAlchemy2", "psycopg"]:
        version(dependency)
except PackageNotFoundError:
    raise unittest.SkipTest("SQLAlchemy/GeoAlchemy2/psycopg must be installed for live tests") from None
try:
    from geoalchemy2 import WKTElement
    from sqlalchemy import create_engine, inspect, select, text
    from sqlalchemy.exc import IntegrityError, DataError
    from sqlalchemy.orm import Session
    from app.db.base import Base
    from app.models import Device, DevicePosition, DeviceStatus, Event, EventHistory, User
except ModuleNotFoundError as error:
    raise unittest.SkipTest(f"Phase 2 dependencies unavailable: {error.name}") from None


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "TEST_DATABASE_URL not supplied; live PostGIS not tested")
class PostgisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(os.environ["TEST_DATABASE_URL"], hide_parameters=True, connect_args={"connect_timeout": 5})

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        self.connection = self.engine.connect()
        self.transaction = self.connection.begin()
        self.session = Session(bind=self.connection, join_transaction_mode="create_savepoint")
        self.suffix = secrets.token_hex(8)

    def tearDown(self):
        self.session.close()
        self.transaction.rollback()
        self.connection.close()

    def test_migration_and_extension(self):
        self.assertEqual(self.connection.scalar(text("SELECT version_num FROM alembic_version")), "0012_binding_secret")
        self.assertTrue(self.connection.scalar(text("SELECT PostGIS_Version()")))
        self.assertTrue(set(Base.metadata.tables) <= set(inspect(self.connection).get_table_names()))

    def test_roundtrip_and_event_device_location_separation(self):
        user = User(username="phase2-" + self.suffix, password_hash="test-fixture-hash-no-login", role="viewer")
        self.session.add(user)
        devices = [Device(device_code=f"phase2-{kind}-{self.suffix}", name=kind, device_type=kind) for kind in ["triangle", "master_cone", "slave_cone"]]
        self.session.add_all(devices)
        self.session.flush()
        device = devices[0]
        point = WKTElement("POINT(116.4 39.9)", srid=4326)
        self.session.add(DeviceStatus(device_id=device.id, battery=80, current_position=point))
        self.session.add(DevicePosition(device_id=device.id, position=point, recorded_at=datetime.now(timezone.utc)))
        event = Event(event_code="phase2-" + self.suffix, title="Phase 2 test", event_type="vehicle_breakdown", location=WKTElement("POINT(116.401 39.9)", srid=4326))
        self.session.add(event)
        self.session.flush()
        self.session.add(EventHistory(event_id=event.id, action="created", new_status="pending"))
        self.session.flush()
        self.assertEqual(event.event_status, "pending")
        self.assertIsNone(event.geometry)
        self.assertEqual(set(self.session.scalars(select(Device.device_type).where(Device.id.in_([d.id for d in devices])))), {"triangle", "master_cone", "slave_cone"})
        point_values = self.connection.execute(text("SELECT GeometryType(position), ST_SRID(position), ST_X(position), ST_Y(position) FROM device_positions WHERE device_id=:device"), {"device": device.id}).one()
        self.assertEqual(tuple(point_values), ("POINT", 4326, 116.4, 39.9))
        event_values = self.connection.execute(text("SELECT GeometryType(location), ST_SRID(location), ST_X(location), ST_Y(location), geometry IS NULL FROM events WHERE id=:event"), {"event": event.id}).one()
        self.assertEqual(tuple(event_values), ("POINT", 4326, 116.401, 39.9, True))
        self.assertEqual(self.session.scalar(select(EventHistory.event_id).where(EventHistory.event_id == event.id)), event.id)
        distance = self.connection.scalar(text("SELECT ST_Distance(e.location::geography,s.current_position::geography) FROM events e CROSS JOIN device_status s WHERE e.id=:event AND s.device_id=:device"), {"event": event.id, "device": device.id})
        self.assertGreater(distance, 0)
        self.assertEqual(self.session.scalar(select(DevicePosition.device_id).where(DevicePosition.device_id == device.id)), device.id)

    def test_database_constraints(self):
        device = Device(device_code="unique-" + self.suffix, name="test", device_type="triangle")
        self.session.add(device)
        self.session.flush()
        with self.assertRaises(IntegrityError):
            with self.session.begin_nested():
                self.session.add(Device(device_code=device.device_code, name="duplicate", device_type="triangle"))
                self.session.flush()
        with self.assertRaises(IntegrityError):
            with self.session.begin_nested():
                self.session.add(DeviceStatus(device_id=device.id, battery=101))
                self.session.flush()
        with self.assertRaises((IntegrityError, DataError)):
            with self.session.begin_nested():
                self.session.add(DevicePosition(device_id=device.id, position=WKTElement("POINT(181 0)", srid=4326), recorded_at=datetime.now(timezone.utc)))
                self.session.flush()
        with self.assertRaises(IntegrityError):
            with self.session.begin_nested():
                self.session.add(DeviceStatus(device_id=-1))
                self.session.flush()
        self.session.add(DeviceStatus(device_id=device.id, battery=50))
        self.session.flush()
        with self.assertRaises(IntegrityError):
            with self.session.begin_nested():
                self.session.execute(text("INSERT INTO device_status (device_id) VALUES (:device)"), {"device": device.id})
        # Materialize and roll back the Session savepoint, then prove the
        # outer fixture transaction remains usable after the rejected insert.
        self.assertEqual(self.session.scalar(text("SELECT 1")), 1)
        self.assertEqual(self.session.scalar(select(DeviceStatus.battery).where(DeviceStatus.device_id == device.id)), 50)
        with self.assertRaises(IntegrityError):
            with self.session.begin_nested():
                self.session.add(EventHistory(event_id=-1, action="invalid-fixture"))
                self.session.flush()
        with self.assertRaises(IntegrityError):
            with self.session.begin_nested():
                self.session.add(DevicePosition(device_id=-1, position=WKTElement("POINT(0 0)", srid=4326), recorded_at=datetime.now(timezone.utc)))
                self.session.flush()

    def test_live_schema_constraints_and_spatial_indexes(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        from verify_database import verify_connection
        result = verify_connection(self.connection)
        self.assertTrue(result["postgis"])

    def test_rollback_removes_fixture_rows(self):
        device = Device(device_code="rollback-" + self.suffix, name="rollback", device_type="triangle")
        self.session.add(device)
        self.session.commit()
        device_id = device.id
        self.session.close()
        self.transaction.rollback()
        with self.engine.connect() as other:
            self.assertIsNone(other.scalar(select(Device.id).where(Device.id == device_id)))
        self.transaction = self.connection.begin()


if __name__ == "__main__":
    unittest.main()
