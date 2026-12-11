from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel


class DebugState(BaseModel):
    buffer_id: str
    running: bool
    host: Literal['0.0.0.0', '127.0.0.1']
    port: int
    protocol: Literal['http', 'tcp', 'udp']
    capacity: int
    retained: int
    total: int
    evicted: int
    preview_bytes: int
    http_body_limit: int
    clients: int


class DebugMessage(BaseModel):
    id: int
    received_at: datetime
    protocol: Literal['http', 'tcp', 'udp']
    port: int
    source: str
    size: int
    content: str
    encoding: Literal['json', 'text', 'hex']
    truncated: bool
    method: str | None = None
    path: str | None = None
    query: dict[str, Any] | None = None
    content_type: str | None = None
    status: int | None = None
    note: str | None = None
    trace_id: str | None = None
    device_code: str | None = None
    target_device_code: str | None = None
    deployment_id: str | None = None
    command_id: str | None = None
    response_content: str | None = None
    response_encoding: str | None = None
    response_size: int | None = None
    response_truncated: bool | None = None
    duration_ms: float | None = None
    client_kind: Literal['device', 'app', 'web', 'unknown'] | None = None
    identity_verified: bool | None = None
    user_id: int | None = None
    username: str | None = None
    claimed_username: str | None = None
    app_session_ref: str | None = None
    device_type: str | None = None
    image_id: str | None = None


class DebugBatch(BaseModel):
    state: DebugState
    messages: list[DebugMessage]
    cursor: int
    missed: int
