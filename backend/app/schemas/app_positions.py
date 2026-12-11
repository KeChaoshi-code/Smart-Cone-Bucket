"""Real cone coordinates relayed by an authenticated App."""
from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator

from app.schemas.api import Code, Input, Latitude, Longitude, aware_time


class AppPositionReport(Input):
    sample_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    device_code: Code
    device_type: Literal['master_cone', 'slave_cone']
    coordinate_system: Literal['WGS84', 'GCJ-02']
    latitude: Latitude
    longitude: Longitude
    recorded_at: datetime
    position_accuracy: Annotated[float, Field(strict=True, ge=0)] | None = None
    speed: Annotated[float, Field(strict=True, ge=0)] | None = None
    heading: Annotated[float, Field(strict=True, ge=0, lt=360)] | None = None

    @field_validator('recorded_at', mode='before')
    @classmethod
    def iso_timestamp(cls, value):
        if not isinstance(value, str):
            raise ValueError('recorded_at must be an ISO 8601 timestamp with timezone')
        return value

    _timestamp = field_validator('recorded_at')(aware_time)
