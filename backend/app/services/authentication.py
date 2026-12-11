"""The single username/password verification path for login and binding."""
from functools import lru_cache
import secrets
from sqlalchemy import select
from app.models import User
from app.core.errors import APIError
from app.core.security import hash_password, verify_password
from app.services.audit import record


@lru_cache(maxsize=1)
def dummy_password_hash():
    return hash_password(secrets.token_urlsafe(32))


def authenticate_user(db, username, password):
    user = db.scalar(select(User).where(User.username == username))
    valid = verify_password(password, user.password_hash if user else dummy_password_hash())
    if not valid or user is None or not user.enabled:
        record(db, 'login', 'auth', actor=('web', None), result='rejected')
        if isinstance(getattr(db, 'info', None), dict):
            db.commit()
        raise APIError(401, 'INVALID_CREDENTIALS', '用户名或密码错误')
    return user
