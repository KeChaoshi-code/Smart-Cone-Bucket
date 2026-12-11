"""SCU1 JPEG ingress. HTTP alone grants a short-lived video/boot lease.

No database access, device heartbeat, control state mutation or packet ACK here.
Only one incomplete frame per registered device and the latest complete JPEG live
in memory. The asyncio listener and HTTP worker threads share the receiver lock.
"""
import asyncio
from dataclasses import dataclass, field
import hashlib
import re
import struct
import threading
import time
import zlib

HEADER = struct.Struct('!4sBBH24s16sIIIIHHHH')
CHUNK_BYTES = 1000
MAX_FRAME_BYTES = 12288
MAX_AGE_MS = 2000
MAX_SESSIONS = 128
COUNTERS = ('packets', 'frames', 'dropped_frames', 'invalid_packets', 'stale_packets')


@dataclass
class Session:
    device_id: int
    boot: str
    generation: str
    expires: float
    enabled: bool
    http_at: float = 0
    closed_seq: int = 0
    pending: dict | None = None
    counters: dict = field(default_factory=lambda: dict.fromkeys(COUNTERS, 0))


class UdpVideoReceiver:
    def __init__(self, frames, clock=time.monotonic):
        self.frames = frames
        self.clock = clock
        self.lock = threading.RLock()
        self.sessions = {}
        self.counters = dict.fromkeys(COUNTERS, 0)
        self.running = False
        self.host = '0.0.0.0'
        self.port = 8083
        self.error = ''

    def sync(self, code, device_id, boot, enabled, remaining_s, *, http_at=0):
        """Called only after HTTP commits; remaining_s comes from HTTP last_seen."""
        now = self.clock()
        with self.lock:
            session = self.sessions.get(code)
            if session and http_at < session.http_at:
                return
            generation = self.frames.generation(device_id)
            if session and (session.boot != boot or session.device_id != device_id):
                self._drop(session)
                self.sessions.pop(code)
                session = None
            if session is None:
                if len(self.sessions) >= MAX_SESSIONS:
                    inactive = [key for key, value in self.sessions.items() if value.expires <= now or not value.enabled]
                    if not inactive:
                        return
                    self.sessions.pop(inactive[0])
                session = Session(device_id, boot, generation, now, enabled)
                self.sessions[code] = session
            if session.generation != generation or not enabled:
                self._drop(session)
            session.enabled = bool(enabled)
            session.http_at = http_at
            session.generation = generation
            session.expires = now + max(0, min(8, remaining_s))

    def _count(self, session, name):
        self.counters[name] += 1
        if session:
            session.counters[name] += 1

    def _drop(self, session):
        if session.pending:
            session.closed_seq = max(session.closed_seq, session.pending['seq'])
            session.pending = None
            self._count(session, 'dropped_frames')

    def expire(self):
        now = self.clock()
        with self.lock:
            for code, session in tuple(self.sessions.items()):
                if session.pending and (now > session.pending['deadline'] or now >= session.expires
                        or not session.enabled or self.frames.generation(session.device_id) != session.generation):
                    self._drop(session)
                if now - session.expires > 60:
                    self.sessions.pop(code)

    def info(self, code):
        with self.lock:
            session = self.sessions.get(code)
            return dict(udp=dict(session.counters) if session else dict.fromkeys(COUNTERS, 0),
                        receiver=dict(running=self.running, host=self.host, port=self.port, error=self.error))

    def receive(self, data):
        """Return compact frame metadata on completion; never retain raw bad data."""
        with self.lock:
            self._count(None, 'packets')
            session = None
            if not HEADER.size <= len(data) <= HEADER.size + CHUNK_BYTES:
                self._count(None, 'invalid_packets')
                return
            (magic, kind, flags, header_bytes, raw_code, raw_boot, seq, total,
             crc, age, index, count, size, reserved) = HEADER.unpack_from(data)
            code_bytes, separator, padding = raw_code.partition(b'\0')
            try:
                code = code_bytes.decode('ascii')
                boot = raw_boot.decode('ascii')
            except UnicodeDecodeError:
                self._count(None, 'invalid_packets')
                return
            session = self.sessions.get(code)
            if session:
                session.counters['packets'] += 1
            if (magic != b'SCU1' or kind != 1 or flags or header_bytes != HEADER.size or reserved
                    or not separator or not code or any(padding)
                    or not re.fullmatch(r'[0-9a-f]{16}', boot) or seq == 0
                    or not 4 <= total <= MAX_FRAME_BYTES or age > MAX_AGE_MS
                    or count != (total + CHUNK_BYTES - 1) // CHUNK_BYTES or index >= count
                    or size != min(CHUNK_BYTES, total - index * CHUNK_BYTES)
                    or len(data) != HEADER.size + size):
                self._count(session, 'invalid_packets')
                return
            now = self.clock()
            if (session is None or boot != session.boot or not session.enabled or now >= session.expires
                    or self.frames.generation(session.device_id) != session.generation):
                self._count(session, 'stale_packets')
                if session and (not session.enabled or now >= session.expires
                        or self.frames.generation(session.device_id) != session.generation):
                    self._drop(session)
                return
            pending = session.pending
            if pending and now > pending['deadline']:
                self._drop(session)
                pending = None
            if seq <= session.closed_seq or pending and seq < pending['seq']:
                self._count(session, 'stale_packets')
                return
            if pending and seq > pending['seq']:
                self._drop(session)
                pending = None
            if pending is None:
                pending = dict(seq=seq, total=total, crc=crc, count=count, chunks={}, first=now,
                               deadline=now + (MAX_AGE_MS - age) / 1000)
                session.pending = pending
            if (total, crc, count) != (pending['total'], pending['crc'], pending['count']):
                self._count(session, 'invalid_packets')
                self._drop(session)
                return
            pending['deadline'] = min(pending['deadline'], now + (MAX_AGE_MS - age) / 1000)
            payload = data[HEADER.size:]
            previous = pending['chunks'].get(index)
            if previous is not None and previous != payload:
                self._count(session, 'invalid_packets')
                self._drop(session)
                return
            pending['chunks'][index] = payload
            if len(pending['chunks']) != count:
                return
            jpeg = b''.join(pending['chunks'][part] for part in range(count))
            if len(jpeg) != total or zlib.crc32(jpeg) != crc or not (jpeg.startswith(b'\xff\xd8') and jpeg.endswith(b'\xff\xd9')):
                self._count(session, 'invalid_packets')
                self._drop(session)
                return
            now = self.clock()
            if now > pending['deadline']:
                self._drop(session)
                return
            estimated_age = max(0, round(MAX_AGE_MS - (pending['deadline'] - now) * 1000))
            metadata = dict(transport='udp', boot_id=boot, frame_seq=seq, source_age_ms=estimated_age,
                            assembly_ms=max(0, round((now - pending['first']) * 1000)))
            published = self.frames.publish(session.device_id, f'udp-{boot}-{seq}', jpeg,
                                hashlib.sha256(jpeg).hexdigest(), metadata, estimated_age, generation=session.generation)
            if not published:
                self._drop(session)
                self._count(session, 'stale_packets')
                return
            session.closed_seq = seq
            session.pending = None
            self._count(session, 'frames')
            return dict(device_code=code, device_type='master_cone', bytes=total,
                        **metadata, udp=dict(session.counters))


class UdpVideoListener(asyncio.DatagramProtocol):
    def __init__(self, receiver, on_frame=None):
        self.receiver = receiver
        self.on_frame = on_frame
        self.transport = None
        self.timer = None
        self.last_trace = {}

    async def start(self, host='0.0.0.0', port=8083):
        self.receiver.host, self.receiver.port = host, port
        self.receiver.error = ''
        try:
            if host not in {'0.0.0.0', '127.0.0.1'} or not (1024 <= port <= 65535 or port == 0):
                raise ValueError('invalid UDP bind configuration')
            await asyncio.get_running_loop().create_datagram_endpoint(lambda: self, local_addr=(host, port))
            self.receiver.port = self.transport.get_extra_info('sockname')[1]
            self.receiver.running = True
            self._sweep()
        except (OSError, ValueError):
            self.receiver.running = False
            self.receiver.error = 'UDP视频端口启动失败，请检查端口占用及VIDEO_UDP_HOST/PORT配置'

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        result = self.receiver.receive(data)
        if result and self.on_frame:
            # One summary per device per second keeps JPEG traffic from flooding
            # the bounded HTTP/App/control trace buffer. Never log JPEG payloads.
            now = self.receiver.clock()
            code = result['device_code']
            previous = self.last_trace.get(code, 0)
            if now - previous >= 1:
                if len(self.last_trace) >= MAX_SESSIONS:
                    self.last_trace.clear()
                self.last_trace[code] = now
                self.on_frame(result, addr, self.receiver.port)

    def error_received(self, exc):
        # Transient datagram loss does not terminate HTTP or reset a control lease.
        self.receiver.error = 'UDP接收发生网络错误，请检查网络及收帧统计'

    def connection_lost(self, exc):
        self.receiver.running = False

    def _sweep(self):
        self.receiver.expire()
        self.timer = asyncio.get_running_loop().call_later(.25, self._sweep)

    async def stop(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.transport:
            self.transport.close()
            self.transport = None
            await asyncio.sleep(0)
        self.receiver.running = False
        with self.receiver.lock:
            for session in self.receiver.sessions.values():
                self.receiver._drop(session)
            self.receiver.sessions.clear()
