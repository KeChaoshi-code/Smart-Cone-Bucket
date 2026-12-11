from datetime import datetime
from typing import Annotated, Literal
from pydantic import Field, field_validator, model_validator
from app.schemas.api import Code, Input, aware_time
ID=Annotated[int,Field(gt=0,le=9223372036854775807,strict=True)]

AlarmType = Literal['device_offline','low_battery','position_abnormal','communication_error','sensor_error',
                    'triangle_task_failed','triangle_out_of_area','triangle_return_failed','master_cone_offline',
                    'slave_cone_offline','cone_tilted','cone_displaced','master_control_link_lost',
                    'slave_follow_lost','follow_distance_abnormal','cone_rejoin_failed']
AlarmState = Literal['open','acknowledged','resolved','closed']


class AlarmReport(Input):
    sample_id: Code
    alarm_type: AlarmType
    active: bool = Field(strict=True)
    observed_at: datetime
    event_id: ID | None = None
    cone_operation_id: ID | None = None
    triangle_task_id: ID | None = None
    description: str | None = Field(default=None,max_length=1000)
    _timestamp = field_validator('observed_at')(aware_time)

    @model_validator(mode='after')
    def one_task(self):
        if self.cone_operation_id is not None and self.triangle_task_id is not None:
            raise ValueError('Only one task domain is allowed')
        return self


class AlarmAction(Input):
    expected_revision: ID
    description: str | None = Field(default=None,max_length=1000)


class AlarmResponse(Input):
    id: int
    alarm_code: str
    alarm_type: AlarmType
    severity: Literal['low','medium','high','critical']
    device_id: int
    event_id: int | None
    cone_operation_id: int | None
    triangle_task_id: int | None
    status: AlarmState
    revision: int
    title: str
    description: str | None
    details: dict
    observed_at: datetime
    created_at: datetime
    updated_at: datetime
    acknowledged_at: datetime | None
    resolved_at: datetime | None
    closed_at: datetime | None


class LogResponse(Input):
    id: int
    actor_type: Literal['web','device','system']
    actor_id: int | None
    action: str
    resource_type: str
    resource_id: int | None
    result: Literal['success','rejected','failed']
    description: str | None
    details: dict
    created_at: datetime


class TaskHistoryResponse(Input):
    id: int
    task_id: int
    action: str
    old_status: str | None
    new_status: str | None
    actor_type: str
    actor_id: int | None
    description: str | None
    details: dict
    created_at: datetime


class TimelineResponse(Input):
    id: str
    event_id: int
    type: Literal['event','triangle_task','cone_operation','cone_member','alarm']
    action: str
    occurred_at: datetime
    source_id: int
    device_id: int | None
    triangle_task_id: int | None
    cone_operation_id: int | None
    alarm_id: int | None
    actor_type: str | None
    actor_id: int | None
    old_status: str | None
    new_status: str | None
    description: str | None
    details: dict
