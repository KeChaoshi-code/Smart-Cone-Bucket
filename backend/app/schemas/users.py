from typing import Annotated, Literal
from pydantic import Field, SecretStr, StringConstraints, model_validator
from app.schemas.api import Input
from app.core.security import PASSWORD_MIN_LENGTH

Username = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r'^[\w.-]+$')]
Password = Annotated[SecretStr, Field(min_length=PASSWORD_MIN_LENGTH, max_length=1024)]

class FirstAdminCreate(Input):
    username: Username
    password: Password
    confirm_password: Password
    @model_validator(mode='after')
    def match_password(self):
        if self.password.get_secret_value() != self.confirm_password.get_secret_value():
            raise ValueError('Password confirmation mismatch')
        return self

class UserCreate(FirstAdminCreate):
    role: Literal['admin','operator','viewer'] = 'viewer'
    account_type: Literal['web','app','both'] = 'both'

    @model_validator(mode='after')
    def app_role(self):
        if self.account_type == 'app' and self.role != 'viewer':
            raise ValueError('App accounts cannot have platform management roles')
        return self
