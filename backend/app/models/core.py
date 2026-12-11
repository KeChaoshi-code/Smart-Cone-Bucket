"""Phase 2 core entities; device, task and event states remain independent."""

from datetime import datetime

from geoalchemy2 import Geometry, WKBElement
from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, Float, ForeignKey,
    Identity, Index, String, Text, func, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.clock_timestamp())


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin','operator','viewer')", name="role_values"),
        CheckConstraint("account_type IN ('web','app','both')", name="account_type_values"),
        CheckConstraint("account_type <> 'app' OR role = 'viewer'", name="app_role"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), server_default="viewer")
    account_type: Mapped[str] = mapped_column(String(16), default='both', server_default='both')
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Device(Timestamps, Base):
    __tablename__ = "devices"
    __table_args__ = (CheckConstraint("device_type IN ('triangle','master_cone','slave_cone')", name="device_type_values"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    device_code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    device_type: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    status: Mapped["DeviceStatus | None"] = relationship(back_populates="device", uselist=False)
    device_token_hash: Mapped[str | None] = mapped_column(String(64))
    binding_code_hash: Mapped[str | None] = mapped_column(String(255))
    binding_code_ciphertext: Mapped[str | None] = mapped_column(Text)
    positions: Mapped[list["DevicePosition"]] = relationship(back_populates="device")


class DeviceStatus(Base):
    __tablename__ = "device_status"
    __table_args__ = (
        CheckConstraint("online_status IN ('unknown','online','offline')", name="online_status_values"),
        CheckConstraint("battery BETWEEN 0 AND 100", name="battery_range"),
        CheckConstraint("position_accuracy >= 0", name="accuracy_range"),
        CheckConstraint("heading >= 0 AND heading < 360", name="heading_range"),
        CheckConstraint("speed >= 0", name="speed_range"),
        Index("ix_device_status_current_position", "current_position", postgresql_using="gist"),
    )

    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="RESTRICT"), primary_key=True)
    online_status: Mapped[str] = mapped_column(String(16), server_default="unknown")
    work_status: Mapped[str] = mapped_column(String(32), server_default="unknown")
    battery: Mapped[float | None] = mapped_column(Float)
    position_accuracy: Mapped[float | None] = mapped_column(Float)
    heading: Mapped[float | None] = mapped_column(Float)
    speed: Mapped[float | None] = mapped_column(Float)
    health_status: Mapped[str] = mapped_column(String(32), server_default="unknown")
    warning_state: Mapped[str] = mapped_column(String(32), server_default="unknown")
    current_position: Mapped[WKBElement | None] = mapped_column(Geometry("POINT", srid=4326, spatial_index=False))
    position_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.clock_timestamp())
    device: Mapped[Device] = relationship(back_populates="status")


class DevicePosition(Base):
    __tablename__ = "device_positions"
    __table_args__ = (
        CheckConstraint("heading >= 0 AND heading < 360", name="heading_range"),
        CheckConstraint("speed >= 0", name="speed_range"),
        CheckConstraint("position_accuracy >= 0", name="accuracy_range"),
        CheckConstraint("ST_X(position) BETWEEN -180 AND 180 AND ST_Y(position) BETWEEN -90 AND 90", name="coordinates_range"),
        Index("ix_device_positions_device_id_recorded_at", "device_id", "recorded_at"),
        Index("ix_device_positions_position", "position", postgresql_using="gist"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="RESTRICT"))
    position: Mapped[WKBElement] = mapped_column(Geometry("POINT", srid=4326, spatial_index=False))
    speed: Mapped[float | None] = mapped_column(Float)
    heading: Mapped[float | None] = mapped_column(Float)
    position_accuracy: Mapped[float | None] = mapped_column(Float)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    device: Mapped[Device] = relationship(back_populates="positions")


EVENT_TYPES = "'vehicle_breakdown','traffic_accident','road_maintenance','facility_repair','temporary_construction','other'"
EVENT_STATUSES = "'pending','active','closing','closed','invalid'"


class Event(Timestamps, Base):
    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint(f"event_type IN ({EVENT_TYPES})", name="event_type_values"),
        CheckConstraint(f"event_status IN ({EVENT_STATUSES})", name="event_status_values"),
        CheckConstraint("severity IN ('low','medium','high','critical')", name="severity_values"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_range"),
        CheckConstraint("lane BETWEEN 1 AND 8", name="lane_range"),
        CheckConstraint("ST_X(location) BETWEEN -180 AND 180 AND ST_Y(location) BETWEEN -90 AND 90", name="coordinates_range"),
        Index("ix_events_location", "location", postgresql_using="gist"),
        Index("ix_events_geometry", "geometry", postgresql_using="gist"),
        Index("ix_events_event_status_created_at", "event_status", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    event_code: Mapped[str] = mapped_column(String(64), unique=True)
    event_type: Mapped[str] = mapped_column(String(32))
    event_status: Mapped[str] = mapped_column(String(16), server_default="pending")
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    location: Mapped[WKBElement] = mapped_column(Geometry("POINT", srid=4326, spatial_index=False))
    geometry: Mapped[WKBElement | None] = mapped_column(Geometry("GEOMETRY", srid=4326, spatial_index=False))
    road_name: Mapped[str | None] = mapped_column(String(200))
    road_direction: Mapped[str | None] = mapped_column(String(64))
    lane: Mapped[int | None] = mapped_column(BigInteger)
    severity: Mapped[str] = mapped_column(String(16), server_default="medium")
    confidence: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(64), server_default="manual")
    expire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    history: Mapped[list["EventHistory"]] = relationship(back_populates="event")


class EventHistory(Base):
    __tablename__ = "event_history"
    __table_args__ = (
        CheckConstraint(f"old_status IN ({EVENT_STATUSES})", name="old_status_values"),
        CheckConstraint(f"new_status IN ({EVENT_STATUSES})", name="new_status_values"),
        Index("ix_event_history_event_id_created_at", "event_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="RESTRICT"))
    action: Mapped[str] = mapped_column(String(64))
    old_status: Mapped[str | None] = mapped_column(String(16))
    new_status: Mapped[str | None] = mapped_column(String(16))
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    event: Mapped[Event] = relationship(back_populates="history")
