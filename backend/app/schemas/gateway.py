"""The direct JSON firmware contract; preserve firmware extension fields."""
from datetime import datetime
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, field_validator, model_validator
from app.schemas.api import Code, Input, Latitude, Longitude, aware_time

Hex16 = Annotated[str, StringConstraints(pattern=r'^[0-9a-fA-F]{16}$')]
Hex32 = Annotated[str, StringConstraints(pattern=r'^[0-9a-fA-F]{32}$')]
Sequence = Annotated[int, Field(strict=True, ge=1, le=4294967295)]
_code = TypeAdapter(Code)


def resolve_device_code(value, default=None):
    """One business identifier; reject conflicting legacy aliases."""
    codes = [_code.validate_python(value[key]) for key in ('device_code', 'deviceId', 'device_id')
             if key in value and value[key] is not None]
    if not codes:
        if default is None:
            raise ValueError('device_code required')
        return default
    if len(set(codes)) != 1:
        raise ValueError('device_code conflict')
    return codes[0]


class Extension(BaseModel):
    model_config = ConfigDict(extra='allow', allow_inf_nan=False)


class Location(Extension):
    latitude: Latitude
    longitude: Longitude
    recorded_at: datetime
    coordinate_system: Literal['WGS84'] = 'WGS84'
    fix_age_ms: Annotated[int, Field(strict=True, ge=0)] = 0
    _timestamp = field_validator('recorded_at')(aware_time)


class SlaveStatus(Extension):
    device_code: Code
    device_type: Literal['slave_cone']
    online: Annotated[bool, Field(strict=True)]
    boot_id: Annotated[str, StringConstraints(pattern=r'^[0-9a-fA-F]{8}$')] | None = None
    task_id: str = Field(default='', max_length=32)
    task_revision: Annotated[int, Field(strict=True, ge=0, le=4294967295)] = 0
    armed: Annotated[bool, Field(strict=True)] = False
    moving: Annotated[bool, Field(strict=True)] = False


class FirmwareStatus(Extension):
    uptime_ms: Annotated[int, Field(strict=True, ge=0, le=4294967295)]
    armed: Annotated[bool, Field(strict=True)]
    moving: Annotated[bool, Field(strict=True)]
    action: Literal['stopped', 'forward', 'backward', 'left', 'right']
    e1: Annotated[int, Field(strict=True, ge=-2147483648, le=2147483647)]
    e2: Annotated[int, Field(strict=True, ge=-2147483648, le=2147483647)]
    location: Location | None = None
    slaves: Annotated[list[SlaveStatus], Field(max_length=1)] = Field(default_factory=list)


class Identity(Extension):
    device_id: Code | None = None
    device_code: Code | None = None
    device_type: Literal['master_cone', 'triangle', 'slave_cone'] = 'master_cone'
    boot_id: Hex16
    request_seq: Sequence
    nonce: Hex16

    @model_validator(mode='after')
    def identity(self):
        if not (self.device_id or self.device_code) or self.device_id and self.device_code and self.device_id != self.device_code:
            raise ValueError('Device identity missing or conflicting')
        return self

    @property
    def code(self):
        return self.device_code or self.device_id


class Receipt(Input):
    command_id: Hex32
    action: str = Field(max_length=32)
    status: Literal['accepted', 'completed', 'rejected', 'stopped']
    reason: str = Field(default='', max_length=256)


class ReplayEvent(Receipt):
    event_seq: Sequence
    target_device_code: Code
    task_revision: Annotated[int, Field(strict=True, ge=0, le=4294967295)]


class Exchange(Identity):
    binding_code: Annotated[str, Field(strict=True, min_length=1, max_length=128)] | None = Field(default=None, repr=False)
    status: FirmwareStatus
    event: Receipt | None = None
    events: Annotated[list[ReplayEvent], Field(max_length=2)] | None = None
    event_base: Annotated[int, Field(strict=True, ge=0, le=4294967295)] = 0


class Step(Input):
    action: Literal['forward', 'backward', 'left', 'right', 'wait']
    value: Annotated[int, Field(strict=True, ge=1, le=10000)]

    @model_validator(mode='after')
    def limit(self):
        low, high = (100, 10000) if self.action == 'wait' else (1, 180) if self.action in {'left', 'right'} else (1, 500)
        if not low <= self.value <= high:
            raise ValueError('Route step outside firmware limits')
        return self


def route_budget(steps):
    return sum((step['value'] if step['action'] == 'wait' else max(5000 if step['action'] in {'left', 'right'} else 12000, step['value'] * 120)) + 100 for step in steps)


class Command(Input):
    action: Literal['ping', 'arm', 'stop', 'disarm', 'forward', 'backward', 'left', 'right', 'reset_encoders', 'snapshot', 'deploy', 'distance_deploy', 'pause', 'resume', 'jog', 'retry', 'skip', 'rejoin']
    pwm: Annotated[int, Field(strict=True, ge=45, le=140)] = 70
    duration_ms: Annotated[int, Field(strict=True, ge=100, le=2000)] = 500
    client_id: Hex32
    request_seq: Sequence
    mode: Literal['hold'] | None = None
    phase: Literal['start', 'renew', 'end'] | None = None
    hold_id: Hex32 | None = None
    steps: Annotated[list[Step], Field(min_length=1, max_length=12)] | None = None
    target_device_code: Code | None = None
    task_id: Hex32 | None = None
    task_phase: Literal['deployment', 'recovery'] | None = None
    task_revision: Annotated[int, Field(strict=True, ge=0, le=4294967295)] | None = None
    planned_spacing_cm: Annotated[int, Field(strict=True, ge=0, le=500)] | None = None
    launch_distance_cm: Annotated[int, Field(strict=True, ge=1, le=500)] | None = None
    slave_steps: Annotated[list[Step], Field(min_length=1, max_length=12)] | None = None
    slave_pwm: Annotated[int, Field(strict=True, ge=45, le=140)] | None = None
    direction: Literal['forward','backward','left','right','stop'] | None = None
    position_confirmed: Annotated[bool,Field(strict=True)] | None = None

    @model_validator(mode='after')
    def semantics(self):
        if self.mode == 'hold':
            if self.phase is None or self.hold_id is None or (self.phase == 'end' and self.action != 'stop') or (self.phase != 'end' and self.action not in {'forward', 'backward', 'left', 'right'}):
                raise ValueError('Invalid hold control')
        elif self.phase is not None or self.hold_id is not None:
            raise ValueError('Hold parameters require hold mode')
        if self.action in {'deploy', 'distance_deploy'}:
            if not self.steps or self.mode or route_budget([step.model_dump() for step in self.steps]) > 120000:
                raise ValueError('Route requires steps and a budget at most 120 seconds')
        elif self.steps is not None:
            raise ValueError('Only deploy accepts route steps')
        if self.action == 'distance_deploy':
            if not self.slave_steps or self.launch_distance_cm is None:
                raise ValueError('Distance cooperation requires both routes and a launch distance')
            if route_budget([step.model_dump() for step in self.slave_steps]) > 120000:
                raise ValueError('Slave route exceeds firmware budget')
            if self.launch_distance_cm > sum(s.value for s in self.steps if s.action in {'forward', 'backward'}):
                raise ValueError('Launch distance exceeds leader path')
        elif any(v is not None for v in (self.launch_distance_cm, self.slave_steps, self.slave_pwm)):
            raise ValueError('Distance cooperation fields require distance_deploy')
        if self.action=='jog':
            if 'duration_ms' not in self.model_fields_set:self.duration_ms=200
            if self.direction is None or self.duration_ms>500:
                raise ValueError('Jog requires direction and a 100–500ms pulse')
        elif self.direction is not None:
            raise ValueError('Only jog accepts direction')
        if self.position_confirmed is not None and self.action!='resume':
            raise ValueError('Position confirmation only applies to resume')
        if self.action in {'pause', 'resume', 'jog', 'retry', 'skip', 'rejoin'}:
            if self.task_id is None or self.mode:
                raise ValueError('Task control requires task_id and cannot use hold')
        elif self.task_id is not None:
            raise ValueError('Only task control accepts task_id')
        return self


class CooperationNode(Input):
    target_device_code: Code
    pwm: Annotated[int, Field(strict=True, ge=45, le=140)] = 70
    steps: Annotated[list[Step], Field(min_length=1, max_length=12)]
    planned_spacing_cm: Annotated[int, Field(strict=True, ge=0, le=500)] = 0

    @model_validator(mode='after')
    def budget(self):
        if route_budget([s.model_dump() for s in self.steps]) > 120000:
            raise ValueError('Route budget exceeds 120 seconds')
        return self


class CooperationStart(Input):
    task_phase: Literal['deployment', 'recovery'] = 'deployment'
    nodes: Annotated[list[CooperationNode], Field(min_length=1, max_length=2)]
    execution_mode: Literal['sequential', 'distance'] = 'sequential'
    launch_distance_cm: Annotated[int, Field(strict=True, ge=1, le=500)] | None = None

    @model_validator(mode='after')
    def mode(self):
        if self.execution_mode == 'distance':
            if len(self.nodes) != 2 or self.launch_distance_cm is None:
                raise ValueError('Distance mode requires two nodes and launch distance')
        elif self.launch_distance_cm is not None:
            raise ValueError('Launch distance only applies to distance mode')
        return self


class CooperationControl(Input):
    action: Literal['pause', 'resume', 'retry', 'skip', 'stop', 'verify']
    confirmed: bool = False
    accept_skipped: bool = False
    position_confirmed: Annotated[bool,Field(strict=True)] = False


class ImageChunk(Identity):
    image_id: Hex32
    kind: Literal['snapshot', 'video'] = 'snapshot'
    total_bytes: Annotated[int, Field(strict=True, ge=4, le=49152)]
    chunk_count: Annotated[int, Field(strict=True, ge=1, le=48)]
    chunk_index: Annotated[int, Field(strict=True, ge=0, le=47)]
    sha256: Annotated[str, StringConstraints(pattern=r'^[0-9a-fA-F]{64}$')]
    data: str = Field(max_length=2800, repr=False)
    chunk_size: Literal[1024, 2048] = 1024
    source_age_ms: Annotated[int, Field(strict=True, ge=0, le=120000)] = 0
    metadata: dict | None = None

    @model_validator(mode='after')
    def layout(self):
        maximum = 12288 if self.kind == 'video' else 49152
        size = 2048 if self.kind == 'video' else 1024
        if self.chunk_size != size or self.total_bytes > maximum or self.chunk_count != (self.total_bytes + size - 1) // size or self.chunk_index >= self.chunk_count:
            raise ValueError('Invalid image chunk layout')
        return self
