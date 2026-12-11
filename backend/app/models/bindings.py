"""Soft binding history with database-enforced one-to-one active ownership."""
from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Identity, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base
from app.models.core import Timestamps


class DeviceBinding(Timestamps, Base):
    __tablename__ = 'device_bindings'
    __table_args__ = (
        CheckConstraint("binding_status IN ('active','inactive')", name='status_values'),
        Index('uq_device_bindings_active_user', 'user_id', unique=True,
              postgresql_where=text("binding_status = 'active'")),
        Index('uq_device_bindings_active_device', 'device_id', unique=True,
              postgresql_where=text("binding_status = 'active'")),
        Index('ix_device_bindings_user_created', 'user_id', 'created_at'),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='RESTRICT'))
    device_id: Mapped[int] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'))
    binding_status: Mapped[str] = mapped_column(String(16), server_default='active')
