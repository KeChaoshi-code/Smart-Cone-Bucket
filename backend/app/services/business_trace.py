"""Observe the real ASGI request/response without consuming or changing bodies."""
import json
import hashlib
import re
import time
from urllib.parse import parse_qsl, unquote
from uuid import uuid4
from app.services.port_debug import HTTP_BODY_LIMIT, PortMonitor, preview, sanitize

business_monitor = PortMonitor()
business_monitor.protocol = 'http'
business_monitor.port = 8082


def trace_user(request, user, client_kind, session_id=None):
    """Only call after authentication; never identify users from decoded JWT hints."""
    state = getattr(request, 'state', None)
    if state is None:
        return
    value = user if isinstance(user, dict) else {'id': getattr(user, 'id', None), 'username': getattr(user, 'username', None)}
    identity = dict(client_kind=client_kind, identity_verified=True)
    if isinstance(value.get('id'), int) and not isinstance(value['id'], bool):
        identity['user_id'] = value['id']
    if isinstance(value.get('username'), str):
        identity['username'] = value['username']
    if client_kind == 'app' and session_id:
        # A stable display reference across token refresh, never a session credential.
        identity['app_session_ref'] = hashlib.sha256(session_id.encode()).hexdigest()[:12]
    state.trace_identity = identity


def document(body):
    if body.startswith(b'SCV0') and len(body) >= 6:
        length = int.from_bytes(body[4:6], 'big')
        if not 1 <= length <= 1200 or len(body) < 6 + length:
            return {}
        body = body[6:6 + length]
    try:
        value = json.loads(body)
        return value if isinstance(value, dict) else {}
    except (ValueError, UnicodeError, RecursionError):
        return {}


def trace_fields(scope, incoming, outgoing, query, default_client_kind, response_headers, status):
    state = scope.get('state', {})
    identity = state.get('trace_identity', {})
    path = scope.get('path', '')
    firmware = path in {'/device/exchange', '/device/image', '/device/video-chunk'} or path.startswith('/api/v1/device-ingest/')
    metadata = {'client_kind': 'device' if firmware else identity.get('client_kind', default_client_kind),
                'identity_verified': bool(identity.get('identity_verified'))}
    for key in ('user_id', 'username', 'app_session_ref'):
        if key in identity:
            metadata[key] = identity[key]
    payload = state.get('trace_payload', {}).get('fields') or document(incoming)
    candidates = [payload, query]
    if status < 400:
        candidates.append(document(outgoing))
    aliases = {'device_code': ('device_code', 'deviceId', 'device_id'), 'device_type': ('device_type',),
               'command_id': ('command_id', 'commandId'), 'image_id': ('image_id', 'imageId'),
               'target_device_code': ('target_device_code',), 'deployment_id': ('deploymentId',)}
    for value in candidates:
        if not isinstance(value, dict):
            continue
        for item in [value, *(value.get(key) for key in ('event', 'command', 'device', 'master', 'metadata'))]:
            if not isinstance(item, dict):
                continue
            for target, names in aliases.items():
                for name in names:
                    found = item.get(name)
                    if target == 'device_code' and not isinstance(found, str):
                        continue  # Database device_id integers are not firmware device codes.
                    if target not in metadata and isinstance(found, (str, int)) and not isinstance(found, bool):
                        metadata[target] = str(found)[:128]
    explicit = state.get('trace_device_code')
    path_device = re.search(r'^/api/v1/(?:gateway/devices|device-ingest)/([^/]+)', path)
    if path_device is None and default_client_kind == 'app':
        path_device = re.search(r'^/api/v1/devices/([^/]+)', path)
    if explicit:
        metadata['device_code'] = explicit
    elif 'device_code' not in metadata and path_device and path_device.group(1) not in {'bind', 'register'}:
        metadata['device_code'] = unquote(path_device.group(1))[:128]
    header_code = response_headers.get(b'x-device-code') or response_headers.get(b'x-device-id')
    if 'device_code' not in metadata and header_code:
        metadata['device_code'] = header_code.decode('utf-8', errors='replace')[:128]
    if not identity.get('username') and isinstance(payload.get('username'), str):
        metadata['claimed_username'] = payload['username'][:64]
    return {key: sanitize(value) for key, value in metadata.items()}


def body_preview(body, content_type):
    if body.startswith(b'SCV0') and len(body) >= 6:
        length = int.from_bytes(body[4:6], 'big')
        try:
            metadata = json.loads(body[6:6 + min(length, 1200)])
            return json.dumps({'format': 'SCV0', 'metadata': sanitize(metadata), 'jpeg_chunk_bytes': max(0, len(body) - 6 - length)}, ensure_ascii=True).encode()
        except (ValueError, UnicodeError):
            return b'[invalid SCV0 metadata]'
    if content_type.startswith(('image/', 'multipart/')):
        return f'[{content_type}: binary content omitted]'.encode()
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict) and 'data' in parsed and ('image_id' in parsed or 'imageId' in parsed):
            parsed['data'] = '[JPEG Base64 omitted]'
            return json.dumps(parsed, ensure_ascii=True).encode()
    except (ValueError, UnicodeError, RecursionError):
        pass
    return body


class BusinessTraceMiddleware:
    def __init__(self, app, default_client_kind='unknown'):
        self.app = app
        self.default_client_kind = default_client_kind

    async def __call__(self, scope, receive, send):
        path = scope.get('path', '')
        if scope['type'] != 'http' or path in {'/health', '/openapi.json', '/docs'} or path.startswith('/api/v1/port-debug'):
            return await self.app(scope, receive, send)
        started = time.monotonic()
        trace_id = uuid4().hex
        incoming = bytearray()
        outgoing = bytearray()
        incoming_size = outgoing_size = 0
        status = 500
        response_type = ''
        response_headers = {}
        captured = False
        headers = dict(scope.get('headers', []))
        content_type = headers.get(b'content-type', b'').decode('latin-1')

        async def wrapped_receive():
            nonlocal incoming_size
            message = await receive()
            if message['type'] == 'http.request':
                body = message.get('body', b'')
                incoming_size += len(body)
                incoming.extend(body[:max(0, HTTP_BODY_LIMIT - len(incoming))])
            return message

        def capture():
            nonlocal captured
            if captured:
                return
            captured = True
            response, encoding, clipped = preview(body_preview(bytes(outgoing), response_type))
            try:
                query = sanitize(dict(parse_qsl(scope.get('query_string', b'').decode('utf-8', errors='replace')[:4096], max_num_fields=100)))
            except ValueError:
                query = {'notice': 'query omitted'}
            metadata = trace_fields(scope, incoming, outgoing, query, self.default_client_kind, response_headers, status)
            request_preview = body_preview(bytes(incoming), content_type)
            if scope.get('state', {}).get('trace_payload'):
                request_preview = json.dumps(scope['state']['trace_payload'], ensure_ascii=False).encode()
            business_monitor.record(request_preview, scope.get('client'),
                port=(scope.get('server') or ('', 8082))[1], method=scope.get('method', ''), path=path[:1024],
                query=query, status=status, trace_id=trace_id, content_type=content_type[:128],
                response_content=response, response_encoding=encoding, response_size=outgoing_size,
                response_truncated=clipped or outgoing_size > HTTP_BODY_LIMIT,
                duration_ms=round((time.monotonic() - started) * 1000, 2),
                note='业务请求与响应；媒体正文仅展示元信息' if response_type.startswith(('image/', 'multipart/')) else '',
                **metadata)
            row = business_monitor.rows[-1]
            row['size'] = incoming_size
            row['truncated'] = row['truncated'] or incoming_size > HTTP_BODY_LIMIT

        async def wrapped_send(message):
            nonlocal status, response_type, response_headers, outgoing_size
            if message['type'] == 'http.response.start':
                status = message['status']
                values = message.get('headers', [])
                response_headers = dict(values)
                response_type = response_headers.get(b'content-type', b'').decode('latin-1')
                message = {**message, 'headers': [*values, (b'x-trace-id', trace_id.encode())]}
                if response_type.startswith(('multipart/', 'image/')):
                    capture()
            elif message['type'] == 'http.response.body' and not captured:
                body = message.get('body', b'')
                outgoing_size += len(body)
                outgoing.extend(body[:max(0, HTTP_BODY_LIMIT - len(outgoing))])
                if not message.get('more_body', False):
                    capture()
            await send(message)
        try:
            await self.app(scope, wrapped_receive, wrapped_send)
        except Exception:
            if not captured:
                outgoing.clear()
                outgoing.extend(b'{"error":{"code":"INTERNAL_ERROR","message":"service internal error"}}')
            raise
        finally:
            capture()
