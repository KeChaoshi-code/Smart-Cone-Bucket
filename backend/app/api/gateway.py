"""Firmware paths are deliberately unwrapped JSON, not the Web API envelope."""
import asyncio
import base64
from datetime import timedelta
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
import jwt
from pydantic import ValidationError, Field
from sqlalchemy import select

from app.api.dependencies import Admin, DB
from app.core.errors import APIError, payload
from app.core.security import AUDIENCE, ISSUER, access_token_claims, signing_key
from app.db.session import get_session_factory
from app.models import AppRecord, AppSession, Device, GatewayDevice, GatewayMedia, User, CooperationPlan
from app.schemas.api import Input
from app.schemas.gateway import Command, Exchange, ImageChunk, CooperationStart, CooperationControl, resolve_device_code
from app.services import gateway as service

router = APIRouter(tags=['device-gateway'])
console = APIRouter(prefix='/api/v1/gateway', tags=['gateway-console'])
DEFAULT_DEVICE = 'CONE-M-001'


def protocol_device_code(device_code: str | None = None, device_id: str | None = None):
    try:
        return resolve_device_code(dict(device_code=device_code, device_id=device_id), DEFAULT_DEVICE)
    except ValueError:
        raise APIError(400, 'device_identity_mismatch', '请使用一致且有效的 device_code') from None


ProtocolDeviceCode = Annotated[str, Depends(protocol_device_code)]


class Empty(Input):
    pass


async def limited_body(request, maximum):
    result = bytearray()
    async with asyncio.timeout(12):
        async for chunk in request.stream():
            if len(result) + len(chunk) > maximum:
                raise APIError(400, 'request_too_large', '请求体超过协议上限')
            result.extend(chunk)
    return bytes(result)


def parse_json(raw):
    try:
        value = json.loads(raw.decode('utf-8'), parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if not isinstance(value, dict):
            raise ValueError()
        # json.loads accepts infinities from an exponent and escaped surrogate text.
        json.dumps(value, allow_nan=False, ensure_ascii=False).encode('utf-8')
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise APIError(400, 'bad_request', '请求体必须为有效 UTF-8 JSON 对象') from None


def validated(model, value):
    try:
        return model.model_validate(value)
    except (ValidationError, ValueError):
        raise APIError(400, 'bad_request', '请求字段与协议约定不一致') from None


async def firmware_body(request, model, *, binary=False):
    raw = await limited_body(request, 3356 if binary else 6144)
    if binary:
        if len(raw) < 7 or raw[:4] != b'SCV0':
            raise APIError(400, 'invalid_video_packet', '视频包必须使用 SCV0')
        length = int.from_bytes(raw[4:6], 'big')
        if not 1 <= length <= 1200 or 6 + length >= len(raw):
            raise APIError(400, 'invalid_video_metadata', '视频元数据长度无效')
        value = parse_json(raw[6:6 + length])
        if value.get('kind') != 'video' or value.get('chunk_size') != 2048:
            raise APIError(400, 'invalid_video_metadata', '视频分片 kind/chunk_size 无效')
        value['data'] = base64.b64encode(raw[6 + length:]).decode()
    else:
        value = parse_json(raw)
    request.state.device_code = value.get('device_code') or value.get('device_id') or DEFAULT_DEVICE
    request.state.device_type = value.get('device_type', 'master_cone')
    return validated(model, value)


@router.post('/device/exchange')
async def exchange(request: Request, db: DB):
    data = await firmware_body(request, Exchange)
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(service.exchange, db, data)


@router.post('/device/image')
async def image(request: Request, db: DB):
    data = await firmware_body(request, ImageChunk)
    if data.kind != 'snapshot':
        raise APIError(400, 'invalid_image_kind', '视频请使用 SCV0 视频接口')
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(service.image_chunk, db, data)


@router.post('/device/video-chunk')
async def video_chunk(request: Request, db: DB):
    data = await firmware_body(request, ImageChunk, binary=True)
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(service.image_chunk, db, data)


@router.post('/command', status_code=202)
def command(data: Command, admin: Admin, db: DB, device_code: ProtocolDeviceCode):
    return service.queue_command(db, admin, device_code, data, global_access=True)


@router.get('/status')
def status(admin: Admin, db: DB, device_code: ProtocolDeviceCode):
    return service.status_snapshot(db, service.device_by_code(db, device_code))


@router.post('/lighting/test', status_code=202)
def lighting_test(data: Empty, admin: Admin, db: DB, device_code: ProtocolDeviceCode):
    return service.lighting_test(db, admin, device_code, global_access=True)


@router.post('/video/start')
def video_start(data: Empty, admin: Admin, db: DB, device_code: ProtocolDeviceCode):
    return service.video_mode(db, admin, device_code, True, global_access=True)


@router.post('/video/stop')
def video_stop(data: Empty, admin: Admin, db: DB, device_code: ProtocolDeviceCode):
    return service.video_mode(db, admin, device_code, False, global_access=True)


@router.post('/video/session')
def video_session(data: Empty, admin: Admin, db: DB, response: Response, device_code: ProtocolDeviceCode):
    device = service.device_by_code(db, device_code)
    now = service.utc()
    token = jwt.encode({'sub': str(admin.id), 'device': device.id, 'iss': ISSUER,
                        'aud': 'risk-platform:video', 'purpose': 'gateway_video', 'exp': now + timedelta(hours=1)}, signing_key(), algorithm='HS256')
    response.set_cookie('cone_video', token, max_age=3600, httponly=True, samesite='strict', path='/video')
    response.headers['Cache-Control'] = 'no-store'
    return dict(device_code=device.device_code, device_type=device.device_type, expires_in=3600)


def media_user(db, request, device):
    header = request.headers.get('authorization', '')
    try:
        # App players cannot always set headers. Never accept query credentials
        # on the native Web video route or for a Web/admin token.
        if not header and request.url.path == '/api/v1/device/video/stream' and request.query_params.get('token'):
            from app.services.app_gateway import authenticate_claims
            claims = access_token_claims(request.query_params['token'])
            user = authenticate_claims(db, claims)
            service.owned_device(db, user, device.device_code)
            from app.services.business_trace import trace_user
            trace_user(request, user, 'app', claims.get('app_session'))
            return user
        if header.lower().startswith('bearer '):
            claims = access_token_claims(header[7:])
            user = db.get(User, int(claims['sub']))
            if user is None or not user.enabled:
                raise ValueError()
            from app.core.accounts import require_account_client
            require_account_client(user, claims.get('client_type', 'web'))
            sid = claims.get('app_session')
            if sid:
                session = db.get(AppSession, sid)
                if not session or session.user_id != user.id or session.revoked or session.expires_at <= service.utc():
                    raise ValueError()
            from app.services.business_trace import trace_user
            trace_user(request, user, claims.get('client_type', 'web'), sid)
            global_access = user.role == 'admin' and claims.get('client_type', 'web') == 'web'
            if not global_access:
                service.owned_device(db, user, device.device_code)
            return user
        token = request.cookies.get('cone_video', '')
        claims = jwt.decode(token, signing_key(), algorithms=['HS256'], issuer=ISSUER,
                            audience='risk-platform:video', options={'require': ['sub', 'device', 'purpose', 'exp']})
        user = db.get(User, int(claims['sub']))
        if claims['purpose'] != 'gateway_video' or claims['device'] != device.id or not user or not user.enabled or user.role != 'admin':
            raise ValueError()
        from app.services.business_trace import trace_user
        trace_user(request, user, 'web')
        return user
    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise APIError(401, 'invalid_video_session', '视频凭证无效或已过期') from None


def jpeg_response(media, device):
    return Response(media.content, media_type='image/jpeg', headers={'X-Device-Code': device.device_code, 'X-Device-Id': device.device_code,
                    'X-Device-Type': device.device_type, 'Cache-Control': 'no-store'})


@router.get('/snapshot/{image_id}.jpg')
def snapshot(image_id: str, request: Request, db: DB):
    if len(image_id) != 32:
        raise APIError(404, 'snapshot_not_found', '快照不存在')
    media = db.get(GatewayMedia, image_id)
    if media is None:
        raise APIError(404, 'snapshot_not_found', '快照不存在')
    device = db.get(Device, media.device_id)
    # Snapshot fetch requires Bearer; the video-only Cookie is not sufficient.
    if not request.headers.get('authorization', '').startswith('Bearer '):
        raise APIError(401, 'auth_required', '需要登录')
    media_user(db, request, device)
    return jpeg_response(media, device)


def video_response(device, request, db, *, boundary='cone-video'):
    media_user(db, request, device)
    state = db.get(GatewayDevice, device.id)
    if not state or not state.video_enabled or state.server_session != service.SERVER_SESSION:
        raise APIError(409, 'video_not_enabled', '请先开启视频预览')
    device_id, code, kind = device.id, device.device_code, device.device_type
    generation = service.frames.generation(device_id)
    delimiter = b'--' + boundary.encode('ascii')
    db.close()  # No request-scoped DB connection is held for an MJPEG stream.

    def still_authorized():
        if service.frames.generation(device_id) != generation:
            return False
        with get_session_factory()() as session:
            current = session.get(Device, device_id)
            state = session.get(GatewayDevice, device_id)
            if not current or not current.enabled or not state or not state.video_enabled or state.server_session != service.SERVER_SESSION:
                return False
            try:
                media_user(session, request, current)
                return True
            except APIError:
                return False

    async def stream():
        sequence = 0
        while not await request.is_disconnected():
            frame = service.frames.get(device_id, fresh=True)
            if frame and frame['sequence'] != sequence:
                if not await asyncio.to_thread(still_authorized):
                    break
                sequence = frame['sequence']
                jpeg = frame['jpeg']
                yield (delimiter + b'\r\nContent-Type: image/jpeg\r\nContent-Length: ' + str(len(jpeg)).encode() +
                       b'\r\nX-Frame-Sequence: ' + str(sequence).encode() + b'\r\n\r\n' + jpeg + b'\r\n')
            else:
                if not await asyncio.to_thread(still_authorized):
                    break
                await asyncio.sleep(.25)
        yield delimiter + b'--\r\n'
    return StreamingResponse(stream(), media_type='multipart/x-mixed-replace; boundary=' + boundary,
                              headers={'X-Device-Code': code, 'X-Device-Id': code, 'X-Device-Type': kind, 'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


@router.get('/video/stream')
def video_stream(request: Request, db: DB, device_code: ProtocolDeviceCode):
    return video_response(service.device_by_code(db, device_code), request, db)


@console.get('/devices')
def console_devices(admin: Admin, db: DB):
    return [dict(id=device.id, code=device.device_code, name=device.name, **service.status_snapshot(db, device))
            for device in db.scalars(select(Device).where(Device.device_type != 'slave_cone').order_by(Device.id))]


@console.get('/devices/{code}')
def console_status(code: str, admin: Admin, db: DB):
    return service.status_snapshot(db, service.device_by_code(db, code))


@console.post('/devices/{code}/command', status_code=202)
def console_command(code: str, data: Command, admin: Admin, db: DB):
    return service.queue_command(db, admin, code, data, global_access=True)


def start_cooperation(db, user, code, data, *, global_access=False):
    from uuid import uuid4
    from app.services import cooperation
    device = service.owned_device(db, user, code, global_access=global_access, lock=True)
    plan = cooperation.create(db, user, device, uuid4().hex,
        [n.model_dump(mode='json') for n in data.nodes], data.task_phase, auto_prepare=True,
        execution_mode=data.execution_mode,launch_distance_cm=data.launch_distance_cm)
    cooperation.start(db, plan, device, service.gateway_state(db, device))
    db.commit()
    return cooperation.snapshot(plan)


def control_cooperation(db, user, code, data, *, global_access=False):
    from app.services import cooperation
    device = service.owned_device(db, user, code, global_access=global_access, lock=True)
    plan = cooperation.active(db, device.id)
    if not plan:
        raise APIError(409, 'no_active_cooperation', '当前设备没有活动接力任务')
    result = cooperation.control(db, plan, device, service.gateway_state(db, device), data.action,
        confirmed=data.confirmed, accept_skipped=data.accept_skipped,position_confirmed=data.position_confirmed)
    db.commit()
    return result


@console.post('/devices/{code}/cooperation/start')
def console_cooperation_start(code: str, data: CooperationStart, admin: Admin, db: DB):
    return start_cooperation(db, admin, code, data, global_access=True)


@console.post('/devices/{code}/cooperation/control')
def console_cooperation_control(code: str, data: CooperationControl, admin: Admin, db: DB):
    return control_cooperation(db, admin, code, data, global_access=True)


@router.post('/cooperation/start')
def cooperation_start(data: CooperationStart, admin: Admin, db: DB, device_code: ProtocolDeviceCode):
    return start_cooperation(db, admin, device_code, data, global_access=True)


@router.post('/cooperation/control')
def cooperation_control(data: CooperationControl, admin: Admin, db: DB, device_code: ProtocolDeviceCode):
    return control_cooperation(db, admin, device_code, data, global_access=True)


@console.post('/devices/{code}/lighting-test', status_code=202)
def console_lighting(code: str, data: Empty, admin: Admin, db: DB):
    return service.lighting_test(db, admin, code, global_access=True)


@console.post('/devices/{code}/video/{action}')
def console_video(code: str, action: str, data: Empty, admin: Admin, db: DB):
    if action not in {'start', 'stop'}:
        raise APIError(404, 'unknown_action', '操作不存在')
    return service.video_mode(db, admin, code, action == 'start', global_access=True)


@console.post('/devices/{code}/video-session')
def console_video_session(code: str, data: Empty, admin: Admin, db: DB, response: Response):
    return video_session(data, admin, db, response, code)


class BindingSecret(Input):
    binding_code: str = Field(min_length=1, max_length=128, repr=False)


@console.put('/devices/{code}/binding-code')
def console_binding_code(code: str, data: BindingSecret, admin: Admin, db: DB):
    device = service.device_by_code(db, code, lock=True)
    from app.services.binding_secrets import configure
    from app.services import cooperation
    if cooperation.active(db, device.id) or any(
        device.device_code in {n['target_device_code'] for n in p.data['nodes']}
        for p in db.scalars(select(CooperationPlan).where(CooperationPlan.state.not_in(cooperation.DONE)))):
        raise APIError(409, 'device_occupied', '请先结束设备所属接力任务，再更换绑定码')
    configure(device, data.binding_code)
    from app.services.audit import record
    record(db, 'binding_code_rotated', 'device', device.id)
    db.commit()
    return {'device_code': device.device_code, 'configured': True}


@console.get('/media/{image_id}.jpg')
def console_media(image_id: str, admin: Admin, db: DB):
    media = db.get(GatewayMedia, image_id) if len(image_id) == 32 else None
    if not media:
        raise APIError(404, 'snapshot_not_found', '快照不存在')
    return jpeg_response(media, db.get(Device, media.device_id))


@console.get('/records')
def console_records(admin: Admin, db: DB, code: str | None = None,
                    limit: Annotated[int, Query(ge=1, le=200)] = 50):
    query = select(AppRecord)
    if code:
        device = service.device_by_code(db, code)
        query = query.where(AppRecord.device_id == device.id)
    from app.services.app_gateway import public_record
    return [{**public_record(db, row), 'kind': row.kind, 'user_id': row.user_id}
            for row in db.scalars(query.order_by(AppRecord.created_at.desc()).limit(limit))]


def install_protocol_errors(app):
    from fastapi.exceptions import RequestValidationError
    from app.core.errors import register_errors
    # Preserve standard envelopes for all existing Web routes.
    original_api = app.exception_handlers[APIError]
    original_validation = app.exception_handlers[RequestValidationError]

    def is_protocol(request):
        return request.url.path.startswith(('/device/', '/video/', '/snapshot/', '/lighting/', '/cooperation/')) or request.url.path in {'/command', '/status'}

    def error_response(request, code, message, status):
        identity = getattr(request.state, 'device_code', request.query_params.get('device_code') or request.query_params.get('device_id', DEFAULT_DEVICE))
        kind = getattr(request.state, 'device_type', 'master_cone')
        return JSONResponse(status_code=status, content={'device_code': identity if isinstance(identity, str) else DEFAULT_DEVICE,
                            'device_type': kind if isinstance(kind, str) else 'master_cone', 'error': code, 'message': message},
                            headers={'Cache-Control': 'no-store'})

    @app.exception_handler(APIError)
    async def api_error(request, error):
        if is_protocol(request):
            return error_response(request, error.code, error.message, error.status)
        return await original_api(request, error)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        if is_protocol(request):
            return error_response(request, 'bad_request', '请求字段与协议约定不一致', 400)
        return await original_validation(request, error)

    # Device firmware also needs identity on DB/HTTP/unexpected JSON failures.
    from starlette.exceptions import HTTPException
    from sqlalchemy.exc import OperationalError, TimeoutError as DatabaseTimeout, IntegrityError
    for error_type, code, message, status in [(HTTPException, 'http_error', '路径或方法不可用', 404),
            (OperationalError, 'database_unavailable', '数据库暂不可用', 503),
            (DatabaseTimeout, 'database_unavailable', '数据库暂不可用', 503),
            (IntegrityError, 'database_conflict', '数据冲突', 409),
            (Exception, 'internal_error', '服务内部错误', 500)]:
        original = app.exception_handlers.get(error_type)
        def handler(previous, code, message, status):
            async def respond(request, error):
                if is_protocol(request):
                    return error_response(request, code, message, getattr(error, 'status_code', status))
                return await previous(request, error)
            return respond
        app.add_exception_handler(error_type, handler(original, code, message, status))
