"""Authenticated App SPV1 video relay; shares validated JPEGs with Web preview."""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import json
import re
import secrets
import struct
import time
from urllib.parse import parse_qsl, urlsplit

import jwt
from sqlalchemy import select

from app.core.errors import APIError

FRAME_HEADER = struct.Struct('!4sBBIIIHHH')
PAYLOAD_BYTES = 1176
MAX_FRAME_BYTES = 256 * 1024
MAX_SESSIONS = 64
MAX_PER_IP = 8
IDLE_SECONDS = 6
PATH = '/api/v1/device/video/stream'


@dataclass(frozen=True)
class Grant:
    device_id: int
    device_code: str
    user_id: int
    binding_id: int
    generation: str
    expires: float
    claims: dict = field(repr=False)
    width: int = 0


@dataclass
class Subscription:
    peer: tuple
    cid: str
    sid: int
    grant: Grant
    fps: int
    last_seen: float
    authorized_until: float
    last_sent: float = 0
    sequence: int = 0
    send_errors: int = 0


def jpeg_width(jpeg):
    """Read JPEG SOF dimensions without decoding or adding an image dependency."""
    if not jpeg.startswith(b'\xff\xd8'):
        return 0
    index = 2
    while index + 3 < len(jpeg):
        if jpeg[index] != 255:
            return 0
        while index < len(jpeg) and jpeg[index] == 255:
            index += 1
        if index >= len(jpeg):
            return 0
        marker = jpeg[index]
        index += 1
        if marker in (0xD9, 0xDA):
            return 0
        if marker == 1 or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > len(jpeg):
            return 0
        length = int.from_bytes(jpeg[index:index + 2], 'big')
        if length < 2 or index + length > len(jpeg):
            return 0
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            return int.from_bytes(jpeg[index + 5:index + 7], 'big') if length >= 8 else 0
        index += length
    return 0


def _check(db, claims, code, previous=None):
    from app.services import gateway, app_gateway
    from app.models import DeviceBinding, GatewayDevice
    user = app_gateway.authenticate_claims(db, claims)
    device = gateway.owned_device(db, user, code)
    binding = db.scalar(select(DeviceBinding).where(DeviceBinding.device_id == device.id,
        DeviceBinding.user_id == user.id, DeviceBinding.binding_status == 'active'))
    if binding is None:
        raise APIError(403, 'forbidden', '设备已解除绑定')
    state = db.get(GatewayDevice, device.id)
    if not state or not gateway.online(state) or state.server_session != gateway.SERVER_SESSION:
        raise APIError(503, 'device_offline', '设备离线，请稍后重试')
    if state.status.get('_cloud_session_ready') is not True:
        raise APIError(503, 'device_offline', '设备尚未完成云端会话确认')
    if state.status.get('video_capable') is not True:
        raise APIError(404, 'not_found', '设备未声明摄像头能力')
    if state.status.get('camera_online') is not True:
        raise APIError(503, 'device_offline', '设备摄像头离线')
    if previous:
        if binding.id != previous.binding_id or gateway.frames.generation(device.id) != previous.generation:
            raise APIError(403, 'forbidden', '设备归属或视频会话已变化，请重新订阅')
        if not state.video_enabled:
            raise APIError(503, 'video_not_enabled', '视频预览已停止')
    return user, device, state, binding


def authorize_subscription(token, code):
    from app.core.security import access_token_claims
    from app.db.session import get_session_factory
    from app.services import gateway
    try:
        claims = access_token_claims(token)
    except jwt.ExpiredSignatureError:
        raise APIError(401, 'token_expired', '视频令牌已过期') from None
    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise APIError(401, 'unauthorized', '需要有效的App登录令牌') from None
    with get_session_factory()() as db:
        user, device, state, binding = _check(db, claims, code)
        if not state.video_enabled:
            gateway.video_mode(db, user, code, True)
        frame = gateway.frames.get(device.id, fresh=True)
        return Grant(device.id, code, user.id, binding.id, gateway.frames.generation(device.id),
                     float(claims['exp']), claims, jpeg_width(frame['jpeg']) if frame else 0)


def validate_subscriptions(grants):
    """Batch the periodic DB checks off the event loop; never retain a DB session."""
    from app.db.session import get_session_factory
    result = {}
    with get_session_factory()() as db:
        for key, grant in grants.items():
            try:
                _check(db, grant.claims, grant.device_code, grant)
                result[key] = None
            except APIError as error:
                result[key] = error
    return result


def _unique_object(items):
    value = {}
    for key, item in items:
        if key in value:
            raise ValueError('duplicate JSON field')
        value[key] = item
    return value


def _invalid_number(value):
    raise ValueError('non-finite JSON number')


def parse_subscription(message):
    cid, target = message.get('cid'), message.get('target')
    if not isinstance(cid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', cid):
        raise APIError(400, 'bad_request', 'cid必须为1到64位字母、数字、下划线或短横线')
    if not isinstance(target, str) or len(target) > 3500 or any(ord(char) < 32 for char in target):
        raise APIError(400, 'bad_request', 'target无效')
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.fragment or parsed.path != PATH:
        raise APIError(404, 'not_found', 'UDP视频订阅接口不存在')
    try:
        pairs = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=10, errors='strict')
    except (ValueError, UnicodeError):
        raise APIError(400, 'bad_request', '查询参数无效') from None
    query = dict(pairs)
    if len(query) != len(pairs) or set(query) - {'device_code', 'token', 'fps', 'w'}:
        raise APIError(400, 'bad_request', '查询参数重复或包含未知字段')
    code, token = query.get('device_code'), query.get('token')
    if not code or len(code) > 64 or not re.fullmatch(r'[A-Za-z0-9_-]+', code):
        raise APIError(400, 'bad_request', '缺少或无效的device_code查询参数')
    if not token:
        raise APIError(401, 'unauthorized', '需要token查询参数中的App登录令牌')
    try:
        fps = int(query.get('fps', '10'))
        width = int(query.get('w', '0'))
        if not 1 <= fps <= 10 or not 0 <= width <= 4096:
            raise ValueError()
    except ValueError:
        raise APIError(400, 'bad_request', 'fps须为1到10，w须为0到4096的整数') from None
    return cid, code, token, fps


class AppVideoUdpServer(asyncio.DatagramProtocol):
    def __init__(self, frames=None, authorize=authorize_subscription, validate=validate_subscriptions,
                 on_event=None, clock=time.monotonic, wall=time.time):
        self.frames = frames
        self.authorize = authorize
        self.validate = validate
        self.on_event = on_event
        self.clock, self.wall = clock, wall
        self.transport = None
        self.running = False
        self.port = 8082
        self.error = ''
        self.sessions = {}
        self.by_peer = {}
        self.pending = {}
        self.cache = {}
        self.tasks = []
        self.rates = OrderedDict()
        self.last_trace = {}
        self.frames_sent = 0
        self.datagrams_sent = 0

    async def start(self, host, port):
        self.port, self.error = port, ''
        if self.frames is None:
            from app.services.gateway import frames
            self.frames = frames
        try:
            await asyncio.get_running_loop().create_datagram_endpoint(lambda: self, local_addr=(host, port))
            self.port = self.transport.get_extra_info('sockname')[1]
            self.running = True
            self.tasks = [asyncio.create_task(self._pump()), asyncio.create_task(self._validate_loop())]
        except OSError:
            self.error = 'App UDP视频入口启动失败，请检查业务同号UDP端口占用'

    def connection_made(self, transport):
        self.transport = transport

    def connection_lost(self, exc):
        self.running = False

    def _send(self, value, peer):
        if not self.transport:
            return False
        try:
            self.transport.sendto(json.dumps(value, separators=(',', ':'), ensure_ascii=True).encode(), peer)
            return True
        except (OSError, RuntimeError):
            return False

    def _trace(self, event, peer, session=None, **fields):
        if self.on_event:
            value = dict(event=event, **fields)
            if session:
                value.update(device_code=session.grant.device_code, sid=session.sid, user_id=session.grant.user_id)
            self.on_event(value, peer, self.port)

    def _error(self, error, peer, cid=None, session=None):
        code = {403: 'forbidden', 404: 'not_found'}.get(error.status, error.code)
        self._send(dict(v=1, t='err', cid=cid, status=error.status,
                        error=dict(code=code, message=error.message)), peer)
        self._trace('error', peer, session, status=error.status, error_code=code)

    def _remove(self, session, reason):
        self.sessions.pop(session.sid, None)
        if self.by_peer.get(session.peer) == session.sid:
            self.by_peer.pop(session.peer, None)
        if not any(item.grant.device_id == session.grant.device_id for item in self.sessions.values()):
            self.cache.pop(session.grant.device_id, None)
            self.last_trace.pop(session.grant.device_id, None)
        self._trace(reason, session.peer, session)

    def _ack(self, session):
        self._send(dict(v=1, t='ack', cid=session.cid, sid=session.sid, status=200,
                        format='image/jpeg', fps=session.fps, w=session.grant.width), session.peer)

    def datagram_received(self, data, peer):
        if not self.running or len(data) > 4096:
            return
        # Bound both auth work and replies. Never log/echo the raw token target.
        now = self.clock()
        count, since = self.rates.get(peer[0], (0, now))
        if now - since >= 1:
            count, since = 0, now
        if count >= 32:
            return
        self.rates[peer[0]] = (count + 1, since)
        self.rates.move_to_end(peer[0])
        if len(self.rates) > 256:
            self.rates.popitem(last=False)
        try:
            message = json.loads(data, object_pairs_hook=_unique_object,
                                 parse_constant=_invalid_number)
            if not isinstance(message, dict) or type(message.get('v')) is not int or message['v'] != 1:
                raise ValueError()
        except (ValueError, UnicodeError, RecursionError):
            return
        kind = message.get('t')
        if not isinstance(kind, str):
            return
        if kind in {'hb', 'unsub'}:
            sid = message.get('sid')
            if type(sid) is not int or not 0 < sid <= 0xFFFFFFFF:
                return
            session = self.sessions.get(sid)
            if not session or session.peer != peer:
                return
            if kind == 'unsub':
                self._remove(session, 'unsubscribe')
            else:
                session.last_seen = now
            return
        if kind != 'sub':
            self._error(APIError(400, 'bad_request', '未知UDP控制报文'), peer)
            return
        try:
            cid, code, token, fps = parse_subscription(message)
        except (ValueError, APIError) as error:
            if not isinstance(error, APIError):
                error = APIError(400, 'bad_request', 'target无效')
            self._error(error, peer, message.get('cid') if isinstance(message.get('cid'), str) and len(message['cid']) <= 64 else None)
            return
        if peer in self.pending:
            return
        if len(self.pending) >= 8:
            self._error(APIError(503, 'server_busy', '订阅请求繁忙，请稍后重试'), peer, cid)
            return
        self.pending[peer] = asyncio.create_task(self._subscribe(peer, cid, code, token, fps))

    async def _subscribe(self, peer, cid, code, token, fps):
        try:
            checked_at = self.clock()
            old = self.sessions.get(self.by_peer.get(peer))
            replacing = old is not None
            if (len(self.sessions) >= MAX_SESSIONS and not replacing
                    or sum(item.peer[0] == peer[0] for item in self.sessions.values()) >= MAX_PER_IP and not replacing):
                raise APIError(503, 'server_busy', '观看会话已达上限，请稍后重试')
            grant = await asyncio.to_thread(self.authorize, token, code)
            if not self.running:
                return
            if self.clock() - checked_at > 1.5:
                raise APIError(503, 'server_busy', '视频鉴权超时，请重试')
            # Concurrent authorizations cannot exceed either limit on completion.
            old = self.sessions.get(self.by_peer.get(peer))
            if old and old.cid == cid:
                if (old.grant.user_id, old.grant.device_id, old.grant.generation, old.grant.binding_id,
                    old.grant.claims.get('app_session')) != (grant.user_id, grant.device_id, grant.generation,
                    grant.binding_id, grant.claims.get('app_session')):
                    raise APIError(400, 'bad_request', '同一cid不能更换设备或身份，请使用新cid')
                old.last_seen = self.clock()
                old.grant = grant
                old.authorized_until = checked_at + 1.5
                self._ack(old)
                return
            if (len(self.sessions) >= MAX_SESSIONS and old is None
                    or sum(item.peer[0] == peer[0] for item in self.sessions.values()) >= MAX_PER_IP and old is None):
                raise APIError(503, 'server_busy', '观看会话已达上限，请稍后重试')
            if old:
                self._remove(old, 'replace')
            sid = secrets.randbits(32)
            while not sid or sid in self.sessions:
                sid = secrets.randbits(32)
            session = Subscription(peer, cid, sid, grant, fps, self.clock(), checked_at + 1.5)
            self.sessions[sid] = session
            self.by_peer[peer] = sid
            self._ack(session)  # Must precede binary packets, including cached frames.
            self._trace('subscribe', peer, session)
        except APIError as error:
            self._error(error, peer, cid)
        except Exception:
            self._error(APIError(503, 'server_busy', '视频鉴权暂不可用，请稍后重试'), peer, cid)
        finally:
            self.pending.pop(peer, None)

    def _pump_once(self):
        now = self.clock()
        groups = {}
        for session in tuple(self.sessions.values()):
            if now - session.last_seen >= IDLE_SECONDS:
                self._remove(session, 'timeout')
                continue
            if session.grant.expires <= self.wall():
                self._error(APIError(401, 'token_expired', '视频令牌已过期'), session.peer, session.cid, session)
                self._remove(session, 'expired')
                continue
            if self.frames.generation(session.grant.device_id) != session.grant.generation:
                self._error(APIError(503, 'video_not_enabled', '视频会话已变化，请重新订阅'), session.peer, session.cid, session)
                self._remove(session, 'video_changed')
                continue
            if now <= session.authorized_until:
                groups.setdefault(session.grant.device_id, []).append(session)
        for device_id, sessions in groups.items():
            frame = self.frames.get(device_id, fresh=True)
            if not frame:
                continue
            from app.services.gateway import utc
            if (utc() - frame['at']).total_seconds() * 1000 + frame.get('source_age_ms', 0) > 2000:
                continue
            if not 4 <= len(frame['jpeg']) <= MAX_FRAME_BYTES:
                continue
            cached = self.cache.get(device_id)
            if not cached or cached[0] != frame['sequence']:
                jpeg = frame['jpeg']
                cached = (frame['sequence'], tuple(jpeg[index:index + PAYLOAD_BYTES] for index in range(0, len(jpeg), PAYLOAD_BYTES)))
                self.cache[device_id] = cached
            sequence, chunks = cached
            for session in sessions:
                if session.sequence == sequence or now - session.last_sent < 1 / session.fps - .001:
                    continue
                # Binding/stop can invalidate frames from an HTTP worker thread.
                if self.frames.generation(device_id) != session.grant.generation:
                    continue
                try:
                    for index, payload in enumerate(chunks):
                        header = FRAME_HEADER.pack(b'SPV1', 1, 1, session.sid, sequence & 0xFFFFFFFF,
                                                   len(frame['jpeg']), index, len(chunks), len(payload))
                        self.transport.sendto(header + payload, session.peer)
                        self.datagrams_sent += 1
                    session.sequence, session.last_sent = sequence, now
                    session.send_errors = 0
                    self.frames_sent += 1
                    if now - self.last_trace.get(device_id, 0) >= 1:
                        self.last_trace[device_id] = now
                        self._trace('frame', session.peer, session, frame_id=sequence & 0xFFFFFFFF,
                                    bytes=len(frame['jpeg']), fragments=len(chunks))
                except (OSError, RuntimeError):
                    session.send_errors += 1
                    if session.send_errors >= 3:
                        self._remove(session, 'send_failed')

    async def _pump(self):
        while self.running:
            self._pump_once()
            await asyncio.sleep(.1)

    async def _refresh(self):
        current = dict(self.sessions)
        if not current:
            return
        checked_at = self.clock()
        try:
            result = await asyncio.to_thread(self.validate, {sid: item.grant for sid, item in current.items()})
        except Exception:
            result = {sid: APIError(503, 'server_busy', '视频鉴权暂不可用') for sid in current}
        for sid, session in current.items():
            if self.sessions.get(sid) is not session:
                continue
            error = result.get(sid, APIError(503, 'server_busy', '视频鉴权暂不可用'))
            if error:
                self._error(error, session.peer, session.cid, session)
                self._remove(session, 'revoked')
            else:
                # A stalled DB refresh never extends its own authorization lease.
                session.authorized_until = checked_at + 1.5

    async def _validate_loop(self):
        while self.running:
            await self._refresh()
            await asyncio.sleep(1)

    def info(self, code=None):
        return dict(running=self.running, port=self.port, error=self.error,
                    sessions=sum(code is None or session.grant.device_code == code for session in tuple(self.sessions.values())),
                    frames_sent=self.frames_sent, datagrams_sent=self.datagrams_sent)

    async def stop(self):
        self.running = False
        tasks = [*self.tasks, *self.pending.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
        self.pending.clear()
        self.sessions.clear()
        self.by_peer.clear()
        self.cache.clear()
        if self.transport:
            self.transport.close()
            self.transport = None
            await asyncio.sleep(0)


app_video_udp = AppVideoUdpServer()
