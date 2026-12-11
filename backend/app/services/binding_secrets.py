"""Recoverable codes only for authorized App responses; hashes still verify input."""
import base64
import hashlib
import json
from cryptography.fernet import Fernet, InvalidToken
from app.core.config import get_setting
from app.core.security import hash_password, signing_key


def cipher():
    source = get_setting('BINDING_CODE_KEY') or signing_key()
    if len(source.encode()) < 32:
        raise ValueError('Binding-code encryption key must contain at least 32 bytes')
    key = hashlib.sha256(b'risk-platform:binding-code:v1\0' + source.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def remember(device, code):
    value = json.dumps({'device_code': device.device_code, 'code': code}, separators=(',', ':')).encode()
    device.binding_code_ciphertext = cipher().encrypt(value).decode('ascii')


def configure(device, code):
    device.binding_code_hash = hash_password(code)
    remember(device, code)


def reveal(device):
    value = getattr(device, 'binding_code_ciphertext', None)
    if not value:
        return None
    try:
        decoded = json.loads(cipher().decrypt(value.encode('ascii')))
        if decoded.get('device_code') == device.device_code and isinstance(decoded.get('code'), str):
            return decoded['code']
    except (InvalidToken, ValueError, TypeError, UnicodeError):
        pass
    return None
