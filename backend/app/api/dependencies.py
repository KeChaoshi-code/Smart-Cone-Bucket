from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.core.security import access_token_claims, verify_device_token
from app.db.session import get_db
from app.models import Device, User
from app.services.audit import set_actor

bearer = HTTPBearer(auto_error=False)
DB = Annotated[Session, Depends(get_db)]
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def verified_web_claims(token: str) -> dict:
    try:
        return access_token_claims(token)
    except jwt.InvalidTokenError:
        raise APIError(401, "INVALID_TOKEN", "登录凭证无效或已过期") from None
    except ValueError:
        raise APIError(503, "AUTH_NOT_CONFIGURED", "认证服务配置未完成") from None


def web_subject(credentials: Credentials) -> int:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise APIError(401, "AUTH_REQUIRED", "需要登录")
    return int(verified_web_claims(credentials.credentials)['sub'])


def current_user(subject: Annotated[int, Depends(web_subject)], db: DB, request: Request = None, credentials: Credentials = None) -> User:
    user = db.get(User, subject)
    if user is None or not user.enabled:
        raise APIError(401, "INVALID_TOKEN", "登录凭证无效或用户已停用")
    set_actor(db,'web',user.id)
    from app.services.bindings import has_binding_history
    from app.services.app_access import authorize_request
    claims = verified_web_claims(credentials.credentials) if credentials is not None else {}
    from app.core.accounts import require_account_client
    require_account_client(user, claims.get('client_type', 'web'))
    if claims.get('app_session'):
        from app.services.app_gateway import authenticate_claims
        authenticate_claims(db, claims)
    from app.services.business_trace import trace_user
    trace_user(request, user, claims.get('client_type', 'web'), claims.get('app_session'))
    token_app = claims.get('client_type') == 'app'
    db.info['app_user_id'] = user.id if token_app or user.role != 'admin' and has_binding_history(db, user.id) else None
    if request is not None:
        authorize_request(db, request)
    return user


def roles(*allowed: str):
    def require(user: Annotated[User, Depends(current_user)]) -> User:
        if user.role not in allowed:
            raise APIError(403, "FORBIDDEN", "无操作权限")
        return user
    return require


Reader = Annotated[User, Depends(roles("admin", "operator", "viewer"))]
Writer = Annotated[User, Depends(roles("admin", "operator"))]
Admin = Annotated[User, Depends(roles("admin"))]


def device_bearer(credentials: Credentials) -> str:
    if credentials is None or not credentials.credentials.startswith("rip_device_"):
        raise APIError(401, "DEVICE_AUTH_REQUIRED", "需要独立设备凭证")
    return credentials.credentials


def ingest_device(device_code: str, token: Annotated[str, Depends(device_bearer)], db: DB, request: Request = None) -> Device:
    # Lock the device, including token and enabled state, until the ingest commits.
    device = db.scalar(select(Device).where(Device.device_code == device_code).with_for_update())
    if device is None:
        raise APIError(404, "DEVICE_NOT_FOUND", "设备不存在")
    if not verify_device_token(token, device.device_token_hash):
        raise APIError(401, "INVALID_DEVICE_TOKEN", "设备凭证无效")
    if not device.enabled:
        raise APIError(403, "DEVICE_DISABLED", "设备已停用")
    set_actor(db,'device',device.id)
    if request is not None:
        request.state.trace_device_code = device.device_code
        request.state.trace_identity = {'client_kind': 'device', 'identity_verified': True}
    return device


IngestDevice = Annotated[Device, Depends(ingest_device)]
