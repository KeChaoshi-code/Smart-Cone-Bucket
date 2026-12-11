"""Password hashing, Web JWTs and separate opaque device credentials."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets

import jwt
from app.core.config import get_setting

ISSUER = "risk-incident-platform"
AUDIENCE = "risk-platform:web"
TOKEN_TTL_SECONDS = 3600
PASSWORD_MIN_LENGTH = 5


def hash_password(password: str) -> str:
    if not 1 <= len(password) <= 1024:
        raise ValueError("Password length is invalid")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=32)
    return "scrypt$32768$8$3$" + base64.urlsafe_b64encode(salt).decode() + "$" + base64.urlsafe_b64encode(digest).decode()


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt64, hash64 = encoded.split("$")
        if (algorithm, n, r, p) != ("scrypt", "32768", "8", "3") or not 1 <= len(password) <= 1024:
            return False
        salt = base64.b64decode(salt64, altchars=b"-_", validate=True)
        expected = base64.b64decode(hash64, altchars=b"-_", validate=True)
        if len(salt) != 16 or len(expected) != 32:
            return False
        actual = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def signing_key() -> str:
    key = get_setting("SECRET_KEY")
    if len(key.encode()) < 32:
        raise ValueError("SECRET_KEY must contain at least 32 bytes")
    return key


def create_access_token(user_id: int, *, client_type: str = 'web') -> str:
    if client_type not in {'web', 'app'}:
        raise ValueError('Invalid client type')
    now = datetime.now(timezone.utc)
    return jwt.encode({
        "sub": str(user_id), "iss": ISSUER, "aud": AUDIENCE,
        "iat": now, "exp": now + timedelta(seconds=TOKEN_TTL_SECONDS),
        "token_type": "web_access", "client_type": client_type, "jti": secrets.token_hex(16),
    }, signing_key(), algorithm="HS256")


def access_token_claims(token: str) -> dict:
    claims = jwt.decode(
        token, signing_key(), algorithms=["HS256"], issuer=ISSUER, audience=AUDIENCE,
        options={"require": ["sub", "iss", "aud", "exp", "iat", "jti", "token_type"]},
    )
    if claims["token_type"] != "web_access" or not isinstance(claims["sub"], str) or not claims["sub"].isdigit():
        raise jwt.InvalidTokenError("Invalid token subject or type")
    user_id = int(claims["sub"])
    if not 0 < user_id <= 9223372036854775807:
        raise jwt.InvalidTokenError("Invalid token subject")
    if claims.get('client_type', 'web') not in {'web', 'app'}:
        raise jwt.InvalidTokenError('Invalid client type')
    return claims


def decode_access_token(token: str) -> int:
    return int(access_token_claims(token)['sub'])


def new_device_token() -> tuple[str, str]:
    token = "rip_device_" + secrets.token_urlsafe(32)
    return token, digest_device_token(token)


def digest_device_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def verify_device_token(token: str, expected: str | None) -> bool:
    return bool(expected and token.startswith("rip_device_") and len(token) <= 128 and hmac.compare_digest(digest_device_token(token), expected))
