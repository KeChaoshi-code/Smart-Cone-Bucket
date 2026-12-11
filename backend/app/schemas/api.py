from datetime import datetime
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from app.services.event_defaults import new_event_code

Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False, strict=True)]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False, strict=True)]
Speed = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Heading = Annotated[float, Field(ge=0, lt=360, allow_inf_nan=False)]
DeviceType = Literal["triangle", "master_cone", "slave_cone"]
EventType = Literal["vehicle_breakdown", "traffic_accident", "road_maintenance", "facility_repair", "temporary_construction", "other"]
EventStatus = Literal["pending", "active", "closing", "closed", "invalid"]


def aware_time(value: datetime | None) -> datetime | None:
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        raise ValueError("Timestamp must include timezone")
    return value


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class UserCredentials(Input):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: str = Field(min_length=1, max_length=1024, repr=False)


class Login(UserCredentials):
    client_type: Literal['web', 'app'] = 'web'


class DeviceCreate(Input):
    device_code: Code
    name: Name
    device_type: DeviceType
    enabled: bool = True

    @field_validator('device_code')
    @classmethod
    def reserved_eie_format(cls, value):
        if value.upper().startswith('EIE') and re.fullmatch(r'EIE-[0-9]{3}', value) is None:
            raise ValueError('EIE device codes require three digits')
        return value


class DevicePatch(Input):
    name: Name | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def valid_patch(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Supply at least one non-null field")
        return self


EIECode = Annotated[str, StringConstraints(pattern=r'^EIE-[0-9]{3}$', min_length=7, max_length=7)]
BindingCode = Annotated[str, StringConstraints(pattern=r'^[0-9]{6}$', min_length=6, max_length=6)]


class DeviceIdentity(Input):
    # Optional for legacy reports; if supplied, validate against the authenticated path.
    device_code: EIECode | None = None
    device_type: DeviceType | None = None
    binding_code: BindingCode | None = Field(default=None, repr=False)

    @model_validator(mode='after')
    def identity_not_null(self):
        if any(getattr(self, name) is None for name in self.model_fields_set & {'device_code','device_type','binding_code'}):
            raise ValueError('Identity fields cannot be null when supplied')
        if self.binding_code is not None and (self.device_code is None or self.device_type is None):
            raise ValueError('Binding code reports require complete device identity')
        return self


class StatusReport(DeviceIdentity):
    work_status: Annotated[str, StringConstraints(min_length=1, max_length=32)] | None = None
    battery: Annotated[float, Field(ge=0, le=100)] | None = None
    position_accuracy: Speed | None = None
    heading: Heading | None = None
    speed: Speed | None = None
    health_status: Annotated[str, StringConstraints(min_length=1, max_length=32)] | None = None
    warning_state: Annotated[str, StringConstraints(min_length=1, max_length=32)] | None = None
    # Online status and heartbeat time are derived by the server.
    @model_validator(mode="after")
    def nonempty(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Supply at least one non-null status field")
        return self


class PositionReport(DeviceIdentity):
    latitude: Latitude
    longitude: Longitude
    speed: Speed | None = None
    heading: Heading | None = None
    position_accuracy: Speed | None = None
    recorded_at: datetime

    _timestamp = field_validator("recorded_at")(aware_time)


class EventCreate(Input):
    lane: Annotated[int, Field(strict=True, ge=1, le=8)] | None = None
    event_code: Code = Field(default_factory=new_event_code)
    event_type: EventType
    title: Title | None = None
    description: str | None = Field(default=None, max_length=10000)
    latitude: Latitude
    longitude: Longitude
    road_name: str | None = Field(default=None, max_length=200)
    road_direction: str | None = Field(default=None, max_length=64)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    confidence: Annotated[float, Field(ge=0, le=1)] | None = None
    source: Annotated[str, StringConstraints(min_length=1, max_length=64)] = "manual"
    expire_at: datetime | None = None

    _timestamp = field_validator("expire_at")(aware_time)


class EventPatch(Input):
    lane: Annotated[int, Field(strict=True, ge=1, le=8)] | None = None
    event_type: EventType | None = None
    title: Title | None = None
    description: str | None = Field(default=None, max_length=10000)
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    road_name: str | None = Field(default=None, max_length=200)
    road_direction: str | None = Field(default=None, max_length=64)
    severity: Literal["low", "medium", "high", "critical"] | None = None
    confidence: Annotated[float, Field(ge=0, le=1)] | None = None
    expire_at: datetime | None = None

    _timestamp = field_validator("expire_at")(aware_time)

    @model_validator(mode="after")
    def valid_patch(self):
        if not self.model_fields_set:
            raise ValueError("Supply at least one field")
        for key in self.model_fields_set & {"event_type", "title", "severity", "latitude", "longitude"}:
            if getattr(self, key) is None:
                raise ValueError("Required fields cannot be null")
        if ("latitude" in self.model_fields_set) != ("longitude" in self.model_fields_set):
            raise ValueError("Supply both latitude and longitude")
        return self


class Transition(Input):
    description: str | None = Field(default=None, max_length=1000)
