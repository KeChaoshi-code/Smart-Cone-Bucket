"""Independent deployment lifecycle; never overload road-event completion."""
from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class CooperationPlan(Base):
    __tablename__ = 'cooperation_plans'
    __table_args__ = (
        UniqueConstraint('user_id', 'request_id', name='uq_cooperation_request'),
        Index('uq_cooperation_gateway_active', 'gateway_id', unique=True,
              postgresql_where=text("state NOT IN ('completed','aborted','cancelled')")),
    )
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='RESTRICT'), index=True)
    gateway_id: Mapped[int] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'))
    request_id: Mapped[str] = mapped_column(String(128))
    fingerprint: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.clock_timestamp())
