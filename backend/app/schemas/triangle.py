from typing import Annotated, Literal
from pydantic import Field, StringConstraints, model_validator
from app.schemas.api import Input, Code, Latitude, Longitude
ID = Annotated[int, Field(gt=0, le=9223372036854775807)]
Text64 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
class TriangleCreate(Input):
    task_code: Code
    device_id: ID | None = None
    event_id: ID
    road_scene: Text64
    traffic_direction: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    target_distance_m: float = Field(gt=0, le=10000, allow_inf_nan=False)
    target_longitude: Longitude
    target_latitude: Latitude

class TaskConfirmation(Input):
    expected_revision: ID | None = None
    state: Literal['deploying','deployed','returning','completed','rejected','paused','aborted','failed']
    actual_longitude: Longitude | None = None
    actual_latitude: Latitude | None = None
    failure_reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)] | None = None
    @model_validator(mode='after')
    def consistent(self):
        if (self.actual_longitude is None) != (self.actual_latitude is None):
            raise ValueError('Supply both actual coordinates')
        if self.state in {'deployed','completed'} and self.actual_longitude is None:
            raise ValueError('Actual position required')
        if self.state in {'rejected','paused','aborted','failed'} and not self.failure_reason:
            raise ValueError('Failure reason required')
        if self.state not in {'rejected','paused','aborted','failed'} and self.failure_reason is not None:
            raise ValueError('Failure reason is only allowed for exception states')
        return self
