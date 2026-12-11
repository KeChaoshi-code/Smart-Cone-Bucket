"""Export public contracts and deterministic crypto vectors; never connects to DB."""
from pathlib import Path
import base64
import hashlib
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


def main():
    from app.main import app as web
    from app.business import app as business
    from app.core.security import hash_password
    from cryptography.fernet import Fernet
    import jwt
    output = ROOT / 'backend-java/src/test/resources/contracts'
    output.mkdir(parents=True, exist_ok=True)
    routes = []
    from fastapi.openapi.docs import get_swagger_ui_html, get_redoc_html, get_swagger_ui_oauth2_redirect_html
    documentation = ROOT / 'backend-java/src/main/resources/api-docs'
    documentation.mkdir(parents=True, exist_ok=True)
    for entry, application in [('management', web), ('business', business)]:
        (documentation / f'openapi-{entry}.json').write_text(json.dumps(application.openapi(), ensure_ascii=False, separators=(',', ':')) + '\n')
        (documentation / f'docs-{entry}.html').write_bytes(get_swagger_ui_html(openapi_url='/openapi.json', title=application.title + ' - Swagger UI', oauth2_redirect_url='/docs/oauth2-redirect').body)
        (documentation / f'redoc-{entry}.html').write_bytes(get_redoc_html(openapi_url='/openapi.json', title=application.title + ' - ReDoc').body)
        for route in application.routes:
            path = getattr(route, 'path', '')
            if not path or path in {'/docs', '/docs/oauth2-redirect', '/redoc', '/openapi.json'}:
                continue
            routes.append({'entry': entry, 'path': path, 'methods': sorted(getattr(route, 'methods', None) or ['WEBSOCKET'])})
    (documentation / 'oauth2-redirect.html').write_bytes(get_swagger_ui_oauth2_redirect_html().body)
    (output / 'routes.json').write_text(json.dumps(routes, ensure_ascii=False, indent=2) + '\n')
    key = 'java-compatibility-vector-key-0123456789'
    password = '联调兼容-Pass123'
    salt = bytes(range(16))
    digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, maxmem=64*1024*1024, dklen=32)
    stored = 'scrypt$32768$8$3$' + base64.urlsafe_b64encode(salt).decode() + '$' + base64.urlsafe_b64encode(digest).decode()
    fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b'risk-platform:binding-code:v1\0' + key.encode()).digest()))
    ciphertext = fernet.encrypt_at_time(json.dumps({'device_code': 'CONE-M-001', 'code': '123456'}, separators=(',', ':')).encode(), 1796904000).decode()
    claims = dict(sub='9302', iss='risk-incident-platform', aud='risk-platform:web', iat=1796904000,
                  exp=1796907600, token_type='web_access', client_type='app', jti='fixed-vector', app_session='session-123')
    vectors = dict(key=key, password=password, password_hash=stored, binding_ciphertext=ciphertext,
                   token=jwt.encode(claims, key, algorithm='HS256'), claims=claims)
    (output / 'crypto.json').write_text(json.dumps(vectors, ensure_ascii=False, indent=2) + '\n')
    samples = [
        {'text': '中文😀\\uABCD', 'a': 1e-7, 'b': 0.0001, 'c': 1e16, 'd': -0.0},
        {'\uffff': 1, '😀': 2, '字段': '换行\n控制\x01'},
        {'values': [1.0, 1e-4, 1e-5, 1e-6, 1e-7, 1e7, 1e15, 1e16, 1e23, -1.234e-15, 5e-324]},
    ]
    json_vectors = [dict(value=value, canonical=json.dumps(value, sort_keys=True, separators=(',', ':')),
                         compact=json.dumps(value, separators=(',', ':'))) for value in samples]
    (output / 'json.json').write_text(json.dumps(json_vectors, ensure_ascii=False, indent=2) + '\n')
    from app.services.udp_video import HEADER, CHUNK_BYTES
    import zlib
    jpeg = b'\xff\xd8' + bytes(range(256)) * 8 + b'\xff\xd9'
    code, boot, frame_sequence = 'JAVA-M-001', '0123456789abcdef', 0xF1234567
    crc = zlib.crc32(jpeg)
    packet_count = (len(jpeg) + CHUNK_BYTES - 1) // CHUNK_BYTES
    packets = []
    for index in range(packet_count):
        chunk = jpeg[index * CHUNK_BYTES:(index + 1) * CHUNK_BYTES]
        header = HEADER.pack(b'SCU1', 1, 0, HEADER.size, code.encode().ljust(24, b'\0'), boot.encode(),
                             frame_sequence, len(jpeg), crc, 10, index, packet_count, len(chunk), 0)
        packets.append(base64.b64encode(header + chunk).decode())
    (output / 'udp.json').write_text(json.dumps(dict(code=code, boot=boot, sequence=frame_sequence, crc=crc,
        jpeg=base64.b64encode(jpeg).decode(), packets=packets), indent=2) + '\n')
    print(f'Exported {len(routes)} public route declarations and Python-generated compatibility vectors; no database access.')


if __name__ == '__main__':
    main()
