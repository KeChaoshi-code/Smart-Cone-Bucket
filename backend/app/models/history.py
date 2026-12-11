"""Phase 8 deterministic alarms and redacted business audit records."""
from datetime import datetime
from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Identity, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base

ALARM_TYPES = ('device_offline','low_battery','position_abnormal','communication_error','sensor_error',
               'triangle_task_failed','triangle_out_of_area','triangle_return_failed','master_cone_offline',
               'slave_cone_offline','cone_tilted','cone_displaced','master_control_link_lost',
               'slave_follow_lost','follow_distance_abnormal','cone_rejoin_failed')


class Alarm(Base):
    __tablename__ = 'alarms'
    __table_args__ = (
        CheckConstraint('alarm_type IN ('+','.join(repr(value) for value in ALARM_TYPES)+')', name='type_values'),
        CheckConstraint("status IN ('open','acknowledged','resolved','closed')", name='state_values'),
        CheckConstraint("severity IN ('low','medium','high','critical')", name='severity_values'),
        CheckConstraint('revision > 0', name='revision_positive'),
        CheckConstraint('triangle_task_id IS NULL OR cone_operation_id IS NULL', name='one_task_domain'),
        Index('uq_alarms_active_condition','condition_key',unique=True,postgresql_where=text("status IN ('open','acknowledged')")),
        Index('ix_alarms_status_created','status','created_at'),
        Index('ix_alarms_device_created','device_id','created_at'),
        Index('ix_alarms_event_created','event_id','created_at'),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    alarm_code: Mapped[str] = mapped_column(String(64), unique=True)
    alarm_type: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(16))
    device_id: Mapped[int] = mapped_column(ForeignKey('devices.id',ondelete='RESTRICT'))
    event_id: Mapped[int | None] = mapped_column(ForeignKey('events.id',ondelete='RESTRICT'))
    cone_operation_id: Mapped[int | None] = mapped_column(ForeignKey('cone_operations.id',ondelete='RESTRICT'))
    triangle_task_id: Mapped[int | None] = mapped_column(ForeignKey('triangle_tasks.id',ondelete='RESTRICT'))
    status: Mapped[str] = mapped_column(String(16),default='open',server_default='open')
    revision: Mapped[int] = mapped_column(BigInteger,default=1,server_default='1')
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB,default=dict,server_default=text("'{}'::jsonb"))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now(),onupdate=func.clock_timestamp())
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    condition_key: Mapped[str] = mapped_column(String(64))
    condition_active: Mapped[bool | None] = mapped_column(Boolean)
    condition_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OperationLog(Base):
    __tablename__ = 'operation_logs'
    __table_args__ = (
        CheckConstraint("actor_type IN ('web','device','system')", name='actor_values'),
        CheckConstraint("result IN ('success','rejected','failed')", name='result_values'),
        Index('ix_operation_logs_resource_created','resource_type','resource_id','created_at'),
        Index('ix_operation_logs_actor_created','actor_type','actor_id','created_at'),
        Index('ix_operation_logs_event_created','event_id','created_at'),
    )
    id: Mapped[int] = mapped_column(BigInteger,Identity(),primary_key=True)
    actor_type: Mapped[str] = mapped_column(String(8))
    actor_id: Mapped[int | None] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str] = mapped_column(String(32))
    resource_id: Mapped[int | None] = mapped_column(BigInteger)
    event_id: Mapped[int | None] = mapped_column(ForeignKey('events.id',ondelete='RESTRICT'))
    result: Mapped[str] = mapped_column(String(16),default='success',server_default='success')
    description: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB,default=dict,server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())
    # Private ledger keys support device report retries without storing secrets.
    idempotency_key: Mapped[str | None] = mapped_column(String(64),unique=True)
    payload_fingerprint: Mapped[str | None] = mapped_column(String(64))
