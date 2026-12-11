"""App-facing adapter served on 8082; existing Web API shapes stay unchanged."""
import asyncio
from email import policy
from email.parser import BytesParser
import secrets
import os
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import Credentials, DB, verified_web_claims
from app.api.gateway import limited_body, parse_json, validated, jpeg_response
from app.core.errors import APIError
from app.models import AppRecord, AppSession, Alarm, Device, DeviceBinding, Event, GatewayDevice, GatewayMedia
from app.schemas.api import Code, Input, Login, UserCredentials
from app.services import app_gateway as service, app_contract as contract, gateway
from app.services.authentication import authenticate_user
from app.services.bindings import unbind_device
from app.realtime.hub import hub
from app.schemas.gateway import resolve_device_code
from app.schemas.app_positions import AppPositionReport
from urllib.parse import urlsplit, urlunsplit

def app_response(response: Response):
    response.headers['Cache-Control'] = 'no-store'


router = APIRouter(prefix='/api/v1', tags=['app'], dependencies=[Depends(app_response)])


def app_user(credentials: Credentials, db: DB, request: Request):
    if credentials is None or credentials.scheme.lower() != 'bearer':
        raise APIError(401, 'auth_required', '需要登录')
    claims = verified_web_claims(credentials.credentials)
    user = service.authenticate_claims(db, claims)
    from app.services.business_trace import trace_user
    trace_user(request, user, 'app', claims.get('app_session'))
    db.info['app_session'] = claims.get('app_session', 'legacy')
    return user


AppUser = Annotated[object, Depends(app_user)]


def app_media_user(request: Request, db: DB):
    header = request.headers.get('authorization', '')
    token = header[7:] if header.lower().startswith('bearer ') else request.query_params.get('token')
    if not token:
        raise APIError(401, 'auth_required', '需要登录或有效的视频令牌')
    claims = verified_web_claims(token)
    user = service.authenticate_claims(db, claims)
    from app.services.business_trace import trace_user
    trace_user(request, user, 'app', claims.get('app_session'))
    return user


AppMediaUser = Annotated[object, Depends(app_media_user)]


class AppLogin(Login):
    # Client/version describe the caller; they never select its account or permissions.
    client: str | None = Field(default=None, max_length=64)
    appVersion: str | None = Field(default=None, max_length=64)


def app_device_code(device_code: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
                    deviceId: Annotated[str | None, Query(min_length=1, max_length=64)] = None):
    try:
        return resolve_device_code(dict(device_code=device_code, deviceId=deviceId))
    except ValueError:
        raise APIError(400, 'bad_request', '需要一致且有效的 device_code') from None


AppDeviceCode = Annotated[str, Depends(app_device_code)]


def external_urls(value, request):
    base = os.environ.get('PUBLIC_GATEWAY_URL', str(request.base_url)).rstrip('/')
    if isinstance(value, list):
        return [external_urls(item, request) for item in value]
    if isinstance(value, dict):
        return {key: [base + url if isinstance(url, str) and url.startswith('/') else url for url in item] if key == 'photoUrls' and isinstance(item, list)
                else udp_video_url(base, item) if key == 'videoUrl' and isinstance(item, str) and item.startswith('/api/v1/device/video/stream?')
                else base + item if key in {'url', 'imageUrl', 'videoUrl'} and isinstance(item, str) and item.startswith('/')
                else external_urls(item, request) for key, item in value.items()}
    return value


def udp_video_url(base, target):
    parsed = urlsplit(base + target)
    return urlunsplit(('udp', parsed.netloc, parsed.path, parsed.query, ''))


async def body(request, maximum=65536):
    value = parse_json(await limited_body(request, maximum))
    def bad_text(item, depth=0):
        if depth > 25:
            return True
        if isinstance(item, str):
            return '\ufffd' in item
        if isinstance(item, dict):
            return any(bad_text(key, depth + 1) or bad_text(value, depth + 1) for key, value in item.items())
        if isinstance(item, list):
            return any(bad_text(value, depth + 1) for value in item)
        return False
    if bad_text(value):
        raise APIError(400, 'bad_request', '文本包含无效编码替换字符或嵌套过深')
    return value


@router.post('/auth/login')
async def login(request: Request, response: Response, db: DB):
    data = validated(AppLogin, await body(request))
    def authenticate():
        try:
            user = authenticate_user(db, data.username, data.password)
        except APIError as error:
            if error.code == 'INVALID_CREDENTIALS':
                raise APIError(401, 'bad_credentials', error.message) from None
            raise
        return service.issue_session(db, user)
    response.headers['Cache-Control'] = 'no-store'
    result = await run_in_threadpool(authenticate)
    from app.services.business_trace import trace_user
    claims = verified_web_claims(result['token'])
    trace_user(request, {**result['user'], 'id': int(claims['sub'])}, 'app', claims.get('app_session'))
    return result


@router.post('/auth/refresh')
async def refresh(request: Request, response: Response, db: DB):
    data = await body(request)
    response.headers['Cache-Control'] = 'no-store'
    result = await run_in_threadpool(service.refresh_session, db, data.get('refresh_token') or data.get('refreshToken'))
    from app.services.business_trace import trace_user
    claims = verified_web_claims(result['token'])
    trace_user(request, {**result['user'], 'id': int(claims['sub'])}, 'app', claims.get('app_session'))
    return result


@router.get('/auth/profile')
def profile(user: AppUser, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return contract.profile(user)


@router.post('/auth/logout', status_code=204)
def logout(request: Request, credentials: Credentials, db: DB):
    if credentials is None:
        return
    user = app_user(credentials, db, request)
    sid = db.info.get('app_session')
    if not sid or sid == 'legacy':
        raise APIError(409, 'session_login_required', '请通过8082 App登录接口建立可撤销会话')
    session = db.get(AppSession, sid)
    session.revoked = True
    db.commit()
    hub.close_user(user.id)


@router.get('/devices')
def devices(request: Request, user: AppUser, db: DB, role: Literal['master', 'slave'] | None = None,
            available_for_deployment: bool = False, device_type: Literal['triangle', 'master_cone', 'slave_cone'] | None = None):
    from app.api.deployments import owned_summaries
    records = owned_summaries(db, user)
    if role:
        records = [r for r in records if r.get('role') == role]
    if device_type:
        records = [r for r in records if r.get('device_type') == device_type]
    if available_for_deployment:
        records = [r for r in records if r.get('device_type') in {'master_cone', 'slave_cone'} and r.get('capabilities', {}).get('cooperation') and r.get('available') and not r.get('occupied')]
    return external_urls({'devices': records}, request)


class Bind(Input):
    username: str | None = Field(default=None, min_length=1, max_length=64)
    password: str | None = Field(default=None, min_length=1, max_length=256, repr=False)
    device_code: Code
    binding_code: str = Field(min_length=1, max_length=128, repr=False)
    device_type: Literal['triangle', 'master_cone', 'slave_cone'] | None = None


@router.post('/devices/bind', status_code=201)
async def bind(request: Request, user: AppUser, db: DB):
    return external_urls(await run_in_threadpool(service.bind, db, user, validated(Bind, await body(request))), request)


@router.post('/devices/{code}/bind', status_code=201)
async def bind_by_id(code: str, request: Request, user: AppUser, db: DB):
    data = await body(request)
    if data.get('device_code', code) != code:
        raise APIError(400, 'device_identity_mismatch', '路径与正文设备编号不一致')
    return external_urls(await run_in_threadpool(service.bind, db, user, validated(Bind, {**data, 'device_code': code})), request)


@router.get('/devices/{code}')
def device_detail(code: str, request: Request, user: AppUser, db: DB):
    from app.api.deployments import owned_summaries
    record = next((r for r in owned_summaries(db, user) if r['device_code'] == code), None)
    if record is None:
        gateway.owned_device(db, user, code)
        raise APIError(404, 'unknown_device', '设备不存在')
    return external_urls(record, request)


@router.delete('/devices/{code}', status_code=204)
@router.delete('/devices/{code}/bind', status_code=204)
def unbind(code: str, user: AppUser, db: DB):
    device = gateway.owned_device(db, user, code, lock=True)
    binding = db.scalar(select(DeviceBinding).where(DeviceBinding.device_id == device.id,
                        DeviceBinding.user_id == user.id, DeviceBinding.binding_status == 'active'))
    # unbind_device commits these changes and the soft binding atomically.
    unbind_device(db, binding.id, user)
    hub.close_user(user.id)


@router.get('/device/status')
def device_status(request: Request, user: AppUser, db: DB, device_code: AppDeviceCode):
    return external_urls(service.device_status(db, user, device_code), request)


@router.post('/device/position', status_code=201)
async def report_device_position(request: Request, response: Response, user: AppUser, db: DB):
    from app.services.app_positions import report
    data = validated(AppPositionReport, await body(request))
    request.state.trace_device_code = data.device_code
    value, created = await run_in_threadpool(report, db, user, data)
    response.status_code = 201 if created else 200
    return value


@router.post('/device/command')
async def device_command(request: Request, user: AppUser, db: DB):
    value = await body(request)
    try:
        resolve_device_code(value)
    except ValueError:
        raise APIError(400, 'bad_request', '需要一致且有效的 device_code') from None
    try:
        return await run_in_threadpool(service.app_command, db, user, value)
    except APIError as error:
        db.rollback()
        # Authentication, ownership and malformed envelopes remain HTTP errors.
        if error.status not in (400, 409) or error.code == 'bad_request' and not value.get('device_code', value.get('deviceId')):
            raise
        reason = {'deployment_in_progress': 'task_running', 'segment_not_awaiting_confirmation': 'not_waiting_confirm',
                  'stop_before_reset': 'busy', 'bad_request': 'param_out_of_range'}.get(error.code, error.code)
        if error.code == 'bad_request' and isinstance(value.get('segments'), list) and len(value['segments']) > 10:
            reason = 'too_many_segments'
        return dict(accepted=False, reason=reason, message=error.message)


@router.post('/tasks', status_code=201)
async def upload_task(request: Request, response: Response, user: AppUser, db: DB):
    value, created = await run_in_threadpool(service.store_record, db, user, 'task', await body(request), request.headers.get('idempotency-key'))
    response.status_code = 201 if created else 200
    return external_urls(contract.record(db, db.get(AppRecord, value['recordId'])), request)


@router.get('/tasks')
def tasks(request: Request, user: AppUser, db: DB,
          page: Annotated[int, Query(ge=1, le=100000)] = 1,
          size: Annotated[int, Query(ge=1, le=200)] = 20,
          device_code: Annotated[str | None, Query(max_length=64)] = None,
          start: Annotated[int | None, Query(alias='from', ge=0, le=253402300799999)] = None,
          end: Annotated[int | None, Query(alias='to', ge=0, le=253402300799999)] = None,
          limit: Annotated[int | None, Query(ge=1, le=200)] = None,
          offset: Annotated[int | None, Query(ge=0, le=100000)] = None):
    return external_urls(contract.records(db, user, 'task', page, limit or size, device_code, start, end, offset), request)


@router.get('/tasks/{identifier}')
def task_detail(identifier: str, request: Request, user: AppUser, db: DB):
    return external_urls(contract.record(db, contract.get_record(db, user, 'task', identifier)), request)


async def snapshot_body(request):
    content_type = request.headers.get('content-type', '')
    if not content_type.lower().startswith('multipart/form-data'):
        return await body(request), None
    raw = await limited_body(request, 1048576)
    try:
        message = BytesParser(policy=policy.default).parsebytes(b'Content-Type: ' + content_type.encode('ascii', errors='strict') + b'\r\nMIME-Version: 1.0\r\n\r\n' + raw)
    except (UnicodeError, ValueError):
        raise APIError(400, 'bad_request', 'multipart请求头无效') from None
    if not message.is_multipart():
        raise APIError(400, 'bad_request', 'multipart 正文无效')
    value, jpeg = {}, None
    parts = list(message.iter_parts())
    if len(parts) > 32:
        raise APIError(400, 'bad_request', '表单字段过多')
    for part in parts:
        name = part.get_param('name', header='content-disposition')
        content = part.get_payload(decode=True)
        if not isinstance(name, str) or not isinstance(content, bytes):
            raise APIError(400, 'bad_request', '表单字段无效')
        if part.get_filename() is not None or part.get_content_type().startswith('image/'):
            if jpeg is not None or len(content) > 524288:
                raise APIError(400, 'bad_request', '只允许一张不超过512 KiB的JPEG')
            jpeg = content
        else:
            try:
                text = content.decode('utf-8')
            except UnicodeError:
                raise APIError(400, 'bad_request', '表单文本必须为UTF-8') from None
            if '\ufffd' in text:
                raise APIError(400, 'bad_request', '表单文本编码无效')
            if name == 'metadata':
                value.update(parse_json(content))
            elif name in {'lane', 'capturedAt'}:
                try:
                    value[name] = int(text)
                except ValueError:
                    raise APIError(400, 'bad_request', '车道与时间字段需为整数') from None
            elif name in {'lat', 'lng'}:
                try:
                    value[name] = None if text.strip().lower() in ('', 'null') else float(text)
                except ValueError:
                    raise APIError(400, 'bad_request', '坐标需为数值') from None
            else:
                value[name] = text
    request.state.trace_payload = {'format': 'multipart/form-data', 'fields': value,
                                   'image': {'bytes': len(jpeg) if jpeg else 0, 'content': 'JPEG omitted'}}
    return value, jpeg


@router.post('/snapshots', status_code=201)
async def upload_snapshot(request: Request, response: Response, user: AppUser, db: DB):
    data, jpeg = await snapshot_body(request)
    value, created = await run_in_threadpool(service.store_record, db, user, 'snapshot', data, request.headers.get('idempotency-key'), jpeg)
    response.status_code = 201 if created else 200
    return external_urls(contract.record(db, db.get(AppRecord, value['recordId'])), request)


@router.get('/snapshots')
def snapshots(request: Request, user: AppUser, db: DB,
              page: Annotated[int, Query(ge=1, le=100000)] = 1,
              size: Annotated[int, Query(ge=1, le=200)] = 20,
              device_code: Annotated[str | None, Query(max_length=64)] = None,
              start: Annotated[int | None, Query(alias='from', ge=0, le=253402300799999)] = None,
              end: Annotated[int | None, Query(alias='to', ge=0, le=253402300799999)] = None,
              limit: Annotated[int | None, Query(ge=1, le=200)] = None):
    return external_urls(contract.records(db, user, 'snapshot', page, limit or size, device_code, start, end), request)


@router.get('/risks')
def risks(request: Request, user: AppUser, db: DB,
          lat: Annotated[float | None, Query(ge=-90, le=90, allow_inf_nan=False)] = None,
          lng: Annotated[float | None, Query(ge=-180, le=180, allow_inf_nan=False)] = None,
          radiusKm: Annotated[float, Query(gt=0, le=100, allow_inf_nan=False)] = 2):
    return external_urls({'risks': service.risk_list(db, user, lat, lng, radiusKm)}, request)


@router.get('/warnings')
def warnings(user: AppUser, db: DB, limit: Annotated[int, Query(ge=1, le=200)] = 50):
    own = select(DeviceBinding.device_id).where(DeviceBinding.user_id == user.id, DeviceBinding.binding_status == 'active')
    result = []
    for alarm in db.scalars(select(Alarm).where(Alarm.device_id.in_(own), Alarm.status.in_(['open', 'acknowledged'])).order_by(Alarm.created_at.desc()).limit(limit)):
        event = db.get(Event, alarm.event_id) if alarm.event_id else None
        result.append(dict(id=str(alarm.id), title=alarm.title, message=alarm.description, type=alarm.alarm_type,
                      severity=alarm.severity, lane=event.lane if event else None, timestamp=int(alarm.created_at.timestamp() * 1000)))
    return result


@router.post('/warnings', status_code=201)
async def upload_warning(request: Request, response: Response, user: AppUser, db: DB):
    value, created = await run_in_threadpool(service.store_record, db, user, 'warning', await body(request), request.headers.get('idempotency-key'))
    response.status_code = 201 if created else 200
    return external_urls(contract.record(db, db.get(AppRecord, value['recordId'])), request)


@router.get('/app/version')
def version():
    return dict(latestVersion=os.environ.get('APP_LATEST_VERSION', '1.0'), versionName=os.environ.get('APP_LATEST_VERSION', '1.0'),
                versionCode=1, url='', releaseNote='接口服务可用；未配置 App 安装包分发',
                updateAvailable=False, forceUpdate=False, downloadUrl=None, configured=False)


@router.post('/feedback', status_code=201)
async def feedback(request: Request, user: AppUser, db: DB):
    result, _ = await run_in_threadpool(service.store_record, db, user, 'feedback', await body(request), request.headers.get('idempotency-key'))
    return contract.record(db, db.get(AppRecord, result['recordId']))


@router.get('/media/{image_id}.jpg')
def media(image_id: str, user: AppMediaUser, db: DB):
    row = db.get(GatewayMedia, image_id) if len(image_id) == 32 else None
    if not row:
        raise APIError(404, 'media_not_found', '图片不存在')
    own = db.scalar(select(AppRecord.id).where(AppRecord.media_id == image_id, AppRecord.user_id == user.id))
    published = db.scalar(select(AppRecord.id).join(Event).where(AppRecord.media_id == image_id,
                    Event.event_status == 'active', (Event.expire_at.is_(None)) | (Event.expire_at > gateway.utc())))
    if not own and not published:
        gateway.owned_device(db, user, db.get(Device, row.device_id).device_code)
    return jpeg_response(row, db.get(Device, row.device_id))


@router.get('/device/video/snapshot.jpg')
def current_video_snapshot(user: AppMediaUser, db: DB, device_code: AppDeviceCode):
    device = gateway.owned_device(db, user, device_code)
    frame = gateway.frames.get(device.id)
    if not frame or (gateway.utc() - frame['at']).total_seconds()*1000 + frame.get('source_age_ms', 0) > 10000:
        raise APIError(409, 'camera_frame_unavailable', '没有最近10秒内的真实相机帧')
    return Response(frame['jpeg'], media_type='image/jpeg', headers={'X-Device-Code': device.device_code, 'X-Device-Id': device.device_code,
                    'X-Device-Type': device.device_type, 'Cache-Control': 'no-store'})


@router.get('/device/video/stream', include_in_schema=False)
def retired_http_video_stream():
    # The POST /video/{action} route would otherwise make Starlette return 405.
    raise APIError(404, 'not_found', 'App实时视频已改用业务同号UDP端口，请使用SPV1订阅')


@router.post('/device/video/{action}')
def video_control(action: str, user: AppUser, db: DB, device_code: AppDeviceCode):
    if action not in {'start', 'stop'}:
        raise APIError(404, 'unknown_action', '视频操作不存在')
    return gateway.video_mode(db, user, device_code, action == 'start')
