"""PostGIS and the six Phase 2 core tables.

Revision ID: 0001_core_tables
Revises: None
"""

from alembic import op
import sqlalchemy as sa
from geoalchemy2 import Geometry

revision = "0001_core_tables"
down_revision = None
branch_labels = None
depends_on = None


def identity():
    return sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False)


def created():
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def updated():
    return sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def spatial(name, geometry_type="POINT", nullable=True):
    return sa.Column(name, Geometry(geometry_type, srid=4326, spatial_index=False), nullable=nullable)


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    op.create_table(
        "users", identity(),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(16), server_default="viewer", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False), created(),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("username", name="uq_users_username"),
        sa.CheckConstraint("role IN ('admin','operator','viewer')", name=op.f("ck_users_role_values")),
    )
    op.create_table(
        "devices", identity(),
        sa.Column("device_code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("device_type", sa.String(16), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False), created(), updated(),
        sa.PrimaryKeyConstraint("id", name="pk_devices"),
        sa.UniqueConstraint("device_code", name="uq_devices_device_code"),
        sa.CheckConstraint("device_type IN ('triangle','master_cone','slave_cone')", name=op.f("ck_devices_device_type_values")),
    )
    op.create_table(
        "device_status",
        sa.Column("device_id", sa.BigInteger(), nullable=False),
        sa.Column("online_status", sa.String(16), server_default="unknown", nullable=False),
        sa.Column("work_status", sa.String(32), server_default="unknown", nullable=False),
        sa.Column("battery", sa.Float()), sa.Column("position_accuracy", sa.Float()),
        sa.Column("heading", sa.Float()), sa.Column("speed", sa.Float()),
        sa.Column("health_status", sa.String(32), server_default="unknown", nullable=False),
        sa.Column("warning_state", sa.String(32), server_default="unknown", nullable=False),
        spatial("current_position"),
        sa.Column("position_recorded_at", sa.DateTime(timezone=True)),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True)), updated(),
        sa.PrimaryKeyConstraint("device_id", name="pk_device_status"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name="fk_device_status_device_id_devices", ondelete="RESTRICT"),
        sa.CheckConstraint("online_status IN ('unknown','online','offline')", name=op.f("ck_device_status_online_status_values")),
        sa.CheckConstraint("battery BETWEEN 0 AND 100", name=op.f("ck_device_status_battery_range")),
        sa.CheckConstraint("position_accuracy >= 0", name=op.f("ck_device_status_accuracy_range")),
        sa.CheckConstraint("heading >= 0 AND heading < 360", name=op.f("ck_device_status_heading_range")),
        sa.CheckConstraint("speed >= 0", name=op.f("ck_device_status_speed_range")),
    )
    op.create_table(
        "device_positions", identity(), sa.Column("device_id", sa.BigInteger(), nullable=False),
        spatial("position", nullable=False),
        sa.Column("speed", sa.Float()), sa.Column("heading", sa.Float()), sa.Column("position_accuracy", sa.Float()),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_device_positions"),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name="fk_device_positions_device_id_devices", ondelete="RESTRICT"),
        sa.CheckConstraint("heading >= 0 AND heading < 360", name=op.f("ck_device_positions_heading_range")),
        sa.CheckConstraint("speed >= 0", name=op.f("ck_device_positions_speed_range")),
        sa.CheckConstraint("position_accuracy >= 0", name=op.f("ck_device_positions_accuracy_range")),
        sa.CheckConstraint("ST_X(position) BETWEEN -180 AND 180 AND ST_Y(position) BETWEEN -90 AND 90", name=op.f("ck_device_positions_coordinates_range")),
    )
    op.create_table(
        "events", identity(), sa.Column("event_code", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("event_status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("title", sa.String(200), nullable=False), sa.Column("description", sa.Text()),
        spatial("location", nullable=False), spatial("geometry", "GEOMETRY"),
        sa.Column("road_name", sa.String(200)), sa.Column("road_direction", sa.String(64)),
        sa.Column("severity", sa.String(16), server_default="medium", nullable=False),
        sa.Column("confidence", sa.Float()),
        sa.Column("source", sa.String(64), server_default="manual", nullable=False), created(), updated(),
        sa.Column("expire_at", sa.DateTime(timezone=True)), sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name="pk_events"),
        sa.UniqueConstraint("event_code", name="uq_events_event_code"),
        sa.CheckConstraint("event_type IN ('vehicle_breakdown','traffic_accident','road_maintenance','facility_repair','temporary_construction','other')", name=op.f("ck_events_event_type_values")),
        sa.CheckConstraint("event_status IN ('pending','active','closing','closed','invalid')", name=op.f("ck_events_event_status_values")),
        sa.CheckConstraint("severity IN ('low','medium','high','critical')", name=op.f("ck_events_severity_values")),
        sa.CheckConstraint("confidence BETWEEN 0 AND 1", name=op.f("ck_events_confidence_range")),
        sa.CheckConstraint("ST_X(location) BETWEEN -180 AND 180 AND ST_Y(location) BETWEEN -90 AND 90", name=op.f("ck_events_coordinates_range")),
    )
    op.create_table(
        "event_history", identity(), sa.Column("event_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.String(64), nullable=False), sa.Column("old_status", sa.String(16)),
        sa.Column("new_status", sa.String(16)), sa.Column("description", sa.Text()), created(),
        sa.PrimaryKeyConstraint("id", name="pk_event_history"),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_event_history_event_id_events", ondelete="RESTRICT"),
        sa.CheckConstraint("old_status IN ('pending','active','closing','closed','invalid')", name=op.f("ck_event_history_old_status_values")),
        sa.CheckConstraint("new_status IN ('pending','active','closing','closed','invalid')", name=op.f("ck_event_history_new_status_values")),
    )
    op.create_index("ix_device_positions_device_id_recorded_at", "device_positions", ["device_id", "recorded_at"])
    op.create_index("ix_events_event_status_created_at", "events", ["event_status", "created_at"])
    op.create_index("ix_event_history_event_id_created_at", "event_history", ["event_id", "created_at"])
    for table, column in [("device_status", "current_position"), ("device_positions", "position"), ("events", "location"), ("events", "geometry")]:
        op.create_index(f"ix_{table}_{column}", table, [column], postgresql_using="gist")


def downgrade():
    for table in ["event_history", "events", "device_positions", "device_status", "devices", "users"]:
        op.drop_table(table)
    # Keep PostGIS: the extension may be shared by unrelated tables.
