from datetime import datetime
from typing import Annotated, Literal
from pydantic import Field, StringConstraints, field_validator, model_validator
from app.schemas.api import Code, Input, Name, aware_time

ID = Annotated[int, Field(gt=0, le=9223372036854775807)]
Spacing = Annotated[float, Field(ge=0.3, le=20, allow_inf_nan=False)]
SlowSpeed = Annotated[float, Field(ge=0.05, le=1, allow_inf_nan=False)]
Layout = Literal['linear','taper','enclosure','irregular']
MemberState = Literal['assigned','following','parked','rejoining','returning','returned','offline','tilted','displaced','follow_lost','failed']
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ConeCreate(Input):
    operation_code: Code
    name: Name
    event_id: ID
    master_device_id: ID | None = None
    default_follow_spacing_m: Spacing = 1.5
    speed_limit_mps: SlowSpeed = 0.5
    layout_label: Layout | None = None


class ConeAction(Input):
    expected_revision: ID
    local_result_confirmed: Literal[True]
    reason: Reason | None = None


class ConePatch(Input):
    expected_revision: ID
    name: Name | None = None
    default_follow_spacing_m: Spacing | None = None
    speed_limit_mps: SlowSpeed | None = None
    layout_label: Layout | None = None

    @model_validator(mode='after')
    def changes(self):
        changes = self.model_fields_set - {'expected_revision'}
        if not changes or any(getattr(self, key) is None for key in changes - {'layout_label'}):
            raise ValueError('Supply non-null changes; only layout_label is nullable')
        return self


class ConeAssignment(Input):
    expected_revision: ID
    device_id: ID
    role: Literal['master','slave']
    sequence_no: int = Field(ge=0, le=63, strict=True)
    follow_spacing_m: Spacing | None = None

    @model_validator(mode='after')
    def master_sequence(self):
        if self.role == 'master' and (self.sequence_no != 0 or self.follow_spacing_m is not None):
            raise ValueError('Master must be zero and cannot follow a predecessor')
        if self.role == 'slave' and self.sequence_no == 0: raise ValueError('Slave sequence begins at one')
        return self


class ConeConfirmation(Input):
    expected_revision: ID  # Member revision, independent of other members.
    confirmation_id: Code
    local_result_confirmed: Literal[True]
    position_recorded_at: datetime | None = None
    _timestamp = field_validator('position_recorded_at')(aware_time)


class ConeStatus(Input):
    operation_id: ID
    expected_revision: ID
    device_operation_status: MemberState
    sequence_no: int | None = Field(default=None, ge=0, le=63, strict=True)
    follow_spacing_m: Spacing | None = None
    communication_quality: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    position_accuracy: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    recorded_at: datetime
    failure_reason: Reason | None = None
    control_mode: Literal['manual_app','idle'] | None = None
    control_link_status: Literal['connected','lost','unknown'] | None = None
    follow_link_status: Literal['connected','lost','unknown'] | None = None
    actual_follow_spacing_m: float | None = Field(default=None,ge=0,allow_inf_nan=False,strict=True)
    _timestamp = field_validator('recorded_at')(aware_time)

    @model_validator(mode='after')
    def exception_reason(self):
        if (self.device_operation_status in {'offline','tilted','displaced','follow_lost','failed'}) != (self.failure_reason is not None):
            raise ValueError('Only exception states require a reason')
        return self
