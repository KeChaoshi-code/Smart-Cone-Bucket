"""Persistent device protocol and App records, shared with existing Web resources."""
from datetime import datetime
from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Identity, Index, Integer, LargeBinary, String, CheckConstraint, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class GatewayDevice(Base):
    __tablename__ = 'gateway_devices'
    device_id: Mapped[int] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'), primary_key=True)
    server_session: Mapped[str] = mapped_column(String(32))
    boot_id: Mapped[str | None] = mapped_column(String(16))
    retired_boots: Mapped[list] = mapped_column(JSONB, default=list)
    request_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    command_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[dict] = mapped_column(JSONB, default=dict)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    control_clients: Mapped[dict] = mapped_column(JSONB, default=dict)
    hold: Mapped[dict | None] = mapped_column(JSONB)
    video_enabled: Mapped[bool] = mapped_column(Boolean, default=False)


class GatewayCommand(Base):
    __tablename__ = 'gateway_commands'
    __table_args__ = (Index('ix_gateway_commands_device_created', 'device_id', 'created_at'),
                     CheckConstraint("status IN ('queued','accepted','completed','rejected','stopped','expired','cancelled')", name='status_values'))
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'))
    user_id: Mapped[int | None] = mapped_column(ForeignKey('users.id', ondelete='RESTRICT'))
    boot_id: Mapped[str] = mapped_column(String(16))
    seq: Mapped[int] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default='queued')
    receipts: Mapped[list] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GatewayUpload(Base):
    __tablename__ = 'gateway_uploads'
    device_id: Mapped[int] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    image_id: Mapped[str] = mapped_column(String(32))
    boot_id: Mapped[str] = mapped_column(String(16))
    total_bytes: Mapped[int] = mapped_column(Integer)
    chunk_count: Mapped[int] = mapped_column(Integer)
    chunk_size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    image_metadata: Mapped[dict] = mapped_column(JSONB)
    content: Mapped[bytes] = mapped_column(LargeBinary, default=bytes)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GatewayMedia(Base):
    __tablename__ = 'gateway_media'
    __table_args__ = (Index('ix_gateway_media_device_created', 'device_id', 'created_at'),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'))
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    image_metadata: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AppSession(Base):
    __tablename__ = 'app_sessions'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='RESTRICT'), index=True)
    refresh_hash: Mapped[str] = mapped_column(String(64), unique=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AppRecord(Base):
    __tablename__ = 'app_records'
    __table_args__ = (UniqueConstraint('user_id', 'kind', 'external_id', name='uq_app_records_owner_kind_external'),
                     CheckConstraint("kind IN ('task','snapshot','feedback','warning')", name='kind_values'),
                     Index('ix_app_records_user_created', 'user_id', 'created_at'))
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(128))
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='RESTRICT'))
    device_id: Mapped[int | None] = mapped_column(ForeignKey('devices.id', ondelete='RESTRICT'))
    event_id: Mapped[int | None] = mapped_column(ForeignKey('events.id', ondelete='RESTRICT'))
    media_id: Mapped[str | None] = mapped_column(ForeignKey('gateway_media.id', ondelete='RESTRICT'))
    kind: Mapped[str] = mapped_column(String(16))
    payload: Mapped[dict] = mapped_column(JSONB)
    fingerprint: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
