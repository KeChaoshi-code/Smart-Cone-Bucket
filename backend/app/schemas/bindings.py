from datetime import datetime
from typing import Annotated, Literal
from pydantic import Field
from app.schemas.api import BindingCode, DeviceCreate, DeviceType, EIECode, Input, UserCredentials
from app.schemas.device_status import DeviceStatusRead


class RegisteredDeviceCreate(DeviceCreate):
    device_code: EIECode


class DeviceIdentification(Input):
    device_code: EIECode
    device_type: DeviceType
    binding_code: BindingCode = Field(repr=False)


class BindDevice(UserCredentials):
    device_code: EIECode
    binding_code: BindingCode = Field(repr=False)


BindingID = Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]


class AdminBindingChange(Input):
    user_id: BindingID
    device_id: BindingID
    # Required even when null: the administrator must review the current snapshot.
    expected_user_binding_id: BindingID | None
    expected_device_binding_id: BindingID | None


class BindingUserRead(Input):
    id: int
    username: str


class BindingDeviceRead(Input):
    id: int
    device_code: str
    device_type: DeviceType


class BindingRead(Input):
    binding_id: int
    binding_status: Literal['active', 'inactive']
    user: BindingUserRead
    device: BindingDeviceRead
    created_at: datetime
    updated_at: datetime


class BindResult(BindingRead):
    access_token: str
    token_type: str = 'bearer'
    expires_in: int


class RegisteredDeviceRead(BindingDeviceRead):
    name: str
    enabled: bool
    created_at: datetime
    updated_at: datetime


class DeviceIdentificationRead(Input):
    device: RegisteredDeviceRead
    binding_code_registered: Literal[True]


class MyDeviceRead(Input):
    binding_id: int
    binding_status: Literal['active']
    device_id: int
    device_code: str
    device_type: DeviceType
    enabled: bool
    online_status: Literal['online', 'offline', 'unknown']
    battery: float | None
    work_status: str
    status: DeviceStatusRead | None
