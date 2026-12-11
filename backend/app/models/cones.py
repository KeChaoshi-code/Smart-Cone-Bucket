"""Manual lead control, local following and confirmed parking records."""
from datetime import datetime
from geoalchemy2 import Geometry, WKBElement
from sqlalchemy import BigInteger, CheckConstraint, DateTime, Float, ForeignKey, ForeignKeyConstraint, Identity, Index, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base

ACTIVE_SQL = "operation_status IN ('created','grouping','ready','active','returning','paused')"


class ConeOperation(Base):
    __tablename__ = 'cone_operations'
    __table_args__ = (
        UniqueConstraint('id', 'operation_status', 'master_device_id', name='uq_cone_operations_reservation_key'),
        CheckConstraint("operation_status IN ('created','grouping','ready','active','returning','completed','paused','failed','aborted')", name='state_values'),
        CheckConstraint('revision > 0', name='revision_positive'),
        CheckConstraint('default_follow_spacing_m BETWEEN 0.3 AND 20', name='spacing_range'),
        CheckConstraint('speed_limit_mps BETWEEN 0.05 AND 1', name='speed_range'),
        CheckConstraint("layout_label IS NULL OR layout_label IN ('linear','taper','enclosure','irregular')", name='layout_values'),
        CheckConstraint("actual_geometry IS NULL OR (GeometryType(actual_geometry) IN ('LINESTRING','POLYGON') AND ST_IsValid(actual_geometry) AND ST_IsSimple(actual_geometry) AND NOT ST_IsEmpty(actual_geometry))", name='actual_valid'),
        Index('uq_cone_operations_active_master', 'master_device_id', unique=True, postgresql_where=text(ACTIVE_SQL)),
        Index('ix_cone_operations_event_created', 'event_id', 'created_at'),
        Index('ix_cone_operations_actual_geometry', 'actual_geometry', postgresql_using='gist'),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    operation_code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    event_id: Mapped[int] = mapped_column(ForeignKey('events.id', ondelete='RESTRICT'))
    master_device_id: Mapped[int] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'))
    operation_status: Mapped[str] = mapped_column(String(16), server_default='created')
    revision: Mapped[int] = mapped_column(BigInteger, server_default='1')
    default_follow_spacing_m: Mapped[float] = mapped_column(Float, server_default='1.5')
    speed_limit_mps: Mapped[float] = mapped_column(Float, server_default='0.5')
    actual_geometry: Mapped[WKBElement | None] = mapped_column(Geometry('GEOMETRY', srid=4326, spatial_index=False))
    geometry_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    layout_label: Mapped[str | None] = mapped_column(String(16))
    paused_from: Mapped[str | None] = mapped_column(String(16))
    failure_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.clock_timestamp())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    returning_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConeOperationDevice(Base):
    __tablename__ = 'cone_operation_devices'
    __table_args__ = (
        # A parent-key FK cascades lifecycle changes into every reservation.
        # Independent member statuses cannot release an active reservation.
        ForeignKeyConstraint(['operation_id', 'operation_status', 'master_device_id'],
                             ['cone_operations.id', 'cone_operations.operation_status', 'cone_operations.master_device_id'],
                             onupdate='CASCADE', ondelete='RESTRICT'),
        UniqueConstraint('operation_id', 'device_id', name='uq_cone_members_operation_device'),
        UniqueConstraint('operation_id', 'sequence_no', name='uq_cone_members_operation_sequence', deferrable=True, initially='DEFERRED'),
        CheckConstraint("(role='master' AND device_id=master_device_id AND sequence_no=0 AND follow_spacing_m IS NULL) OR (role='slave' AND device_id<>master_device_id AND sequence_no BETWEEN 1 AND 63)", name='role_sequence'),
        CheckConstraint("device_operation_status IN ('assigned','following','parked','rejoining','returning','returned','offline','tilted','displaced','follow_lost','failed')", name='member_state_values'),
        CheckConstraint('follow_spacing_m IS NULL OR follow_spacing_m BETWEEN 0.3 AND 20', name='spacing_range'),
        CheckConstraint('communication_quality IS NULL OR communication_quality BETWEEN 0 AND 1', name='quality_range'),
        CheckConstraint('position_accuracy IS NULL OR position_accuracy >= 0', name='accuracy_range'),
        CheckConstraint('revision > 0', name='revision_positive'),
        CheckConstraint("parked_position IS NULL OR (role='slave' AND ST_X(parked_position) BETWEEN -180 AND 180 AND ST_Y(parked_position) BETWEEN -90 AND 90)", name='park_coordinates'),
        CheckConstraint("control_mode IS NULL OR (role='master' AND control_mode IN ('manual_app','idle'))", name='control_mode_values'),
        CheckConstraint("control_link_status IS NULL OR (role='master' AND control_link_status IN ('connected','lost','unknown'))", name='control_link_values'),
        CheckConstraint("follow_link_status IS NULL OR (role='slave' AND follow_link_status IN ('connected','lost','unknown'))", name='follow_link_values'),
        CheckConstraint("actual_follow_spacing_m IS NULL OR (role='slave' AND actual_follow_spacing_m >= 0 AND actual_follow_spacing_m < 'Infinity'::float8)", name='measured_spacing_range'),
        Index('uq_cone_members_active_device', 'device_id', unique=True, postgresql_where=text(ACTIVE_SQL)),
        Index('ix_cone_members_parked_position', 'parked_position', postgresql_using='gist'),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    operation_id: Mapped[int] = mapped_column(BigInteger)
    operation_status: Mapped[str] = mapped_column(String(16))
    master_device_id: Mapped[int] = mapped_column(BigInteger)
    device_id: Mapped[int] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'))
    role: Mapped[str] = mapped_column(String(8))
    sequence_no: Mapped[int] = mapped_column(BigInteger)
    follow_spacing_m: Mapped[float | None] = mapped_column(Float)
    device_operation_status: Mapped[str] = mapped_column(String(16), server_default='assigned')
    revision: Mapped[int] = mapped_column(BigInteger, server_default='1')
    parked_position: Mapped[WKBElement | None] = mapped_column(Geometry('POINT', srid=4326, spatial_index=False))
    parked_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    parked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejoined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    communication_quality: Mapped[float | None] = mapped_column(Float)
    position_accuracy: Mapped[float | None] = mapped_column(Float)
    state_before_exception: Mapped[str | None] = mapped_column(String(16))
    failure_reason: Mapped[str | None] = mapped_column(Text)
    last_report_fingerprint: Mapped[str | None] = mapped_column(String(64))
    control_mode: Mapped[str | None] = mapped_column(String(16))
    control_link_status: Mapped[str | None] = mapped_column(String(16))
    follow_link_status: Mapped[str | None] = mapped_column(String(16))
    actual_follow_spacing_m: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.clock_timestamp())


class ConeOperationHistory(Base):
    """Parking/rejoin and lifecycle evidence, not Phase 8 general audit logs."""
    __tablename__ = 'cone_operation_history'
    __table_args__ = (
        CheckConstraint("actor_type IN ('web','device')", name='actor_values'),
        UniqueConstraint('operation_id', 'confirmation_id', name='uq_cone_history_confirmation'),
        Index('ix_cone_history_operation_created', 'operation_id', 'created_at'),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    operation_id: Mapped[int] = mapped_column(ForeignKey('cone_operations.id', ondelete='RESTRICT'))
    device_id: Mapped[int | None] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'))
    actor_type: Mapped[str] = mapped_column(String(8))
    actor_id: Mapped[int] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(64))
    old_status: Mapped[str | None] = mapped_column(String(16))
    new_status: Mapped[str | None] = mapped_column(String(16))
    confirmation_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
