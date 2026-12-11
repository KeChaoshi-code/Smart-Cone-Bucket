"""Independent triangle task state and WGS84 task positions."""
from datetime import datetime
from geoalchemy2 import Geometry, WKBElement
from sqlalchemy import BigInteger, CheckConstraint, DateTime, Float, ForeignKey, Identity, Index, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base

ACTIVE_SQL = "task_status IN ('created','checking','deploying','deployed','return_requested','returning','paused')"

class TriangleTask(Base):
    __tablename__ = 'triangle_tasks'
    __table_args__ = (
        CheckConstraint("task_status IN ('created','checking','deploying','deployed','return_requested','returning','completed','rejected','paused','aborted','failed')", name='task_status_values'),
        CheckConstraint('revision > 0', name='revision_positive'),
        CheckConstraint('target_distance_m > 0 AND target_distance_m <= 10000', name='distance_range'),
        CheckConstraint('ST_X(target_position) BETWEEN -180 AND 180 AND ST_Y(target_position) BETWEEN -90 AND 90', name='target_coordinates_range'),
        CheckConstraint('ST_X(actual_position) BETWEEN -180 AND 180 AND ST_Y(actual_position) BETWEEN -90 AND 90', name='actual_coordinates_range'),
        Index('uq_triangle_tasks_active_device', 'device_id', unique=True, postgresql_where=text(ACTIVE_SQL)),
        Index('ix_triangle_tasks_target_position', 'target_position', postgresql_using='gist'),
        Index('ix_triangle_tasks_actual_position', 'actual_position', postgresql_using='gist'),
        Index('ix_triangle_tasks_event_id_created_at', 'event_id', 'created_at'),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    task_code: Mapped[str] = mapped_column(String(64), unique=True)
    device_id: Mapped[int] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'))
    event_id: Mapped[int] = mapped_column(ForeignKey('events.id', ondelete='RESTRICT'))
    road_scene: Mapped[str] = mapped_column(String(64))
    traffic_direction: Mapped[str] = mapped_column(String(128))
    target_distance_m: Mapped[float] = mapped_column(Float)
    target_position: Mapped[WKBElement] = mapped_column(Geometry('POINT', srid=4326, spatial_index=False))
    actual_position: Mapped[WKBElement | None] = mapped_column(Geometry('POINT', srid=4326, spatial_index=False))
    revision: Mapped[int] = mapped_column(BigInteger, server_default='1')
    task_status: Mapped[str] = mapped_column(String(32), server_default='created')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deployed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    return_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_reason: Mapped[str | None] = mapped_column(Text)
