from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict
from app.schemas.api import Latitude, Longitude


class StatusPoint(BaseModel):
    type: Literal['Point']
    coordinates: tuple[Longitude, Latitude]


class DeviceStatusRead(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    device_id: int
    online_status: Literal['online', 'offline', 'unknown']
    work_status: str
    battery: float | None
    position_accuracy: float | None
    heading: float | None
    speed: float | None
    health_status: str
    warning_state: str
    position_recorded_at: datetime | None
    last_heartbeat_at: datetime | None
    updated_at: datetime
    current_position: StatusPoint | None
