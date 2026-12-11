"""Bounded, ephemeral development receiver. Never dispatches business commands."""
import asyncio
from collections import deque
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import re
import socket
from urllib.parse import parse_qsl
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import uvicorn

from app.core.errors import APIError
from app.services.audit import PRIVATE, safe

CAPACITY = 500
PREVIEW_BYTES = 8192
HTTP_BODY_LIMIT = 65536
PRIVATE_FIELD = re.compile(PRIVATE.pattern + r'|api.?key|passwd|pwd|access.?key', re.I)


def sanitize(value, depth=0):
    """Admin debug previews expose binding_code; persistent audit uses its own safe()."""
    if depth > 20:
        return '[嵌套内容已省略]'
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            key = str(key)
            if key == 'binding_code':
                # Preserve the exact code, even if it resembles another credential.
                # Unexpected structured values still undergo recursive redaction.
                result[key] = item[:10000] if isinstance(item, str) else sanitize(item, depth + 1)
            else:
                result[key] = '[REDACTED]' if PRIVATE_FIELD.search(key) else sanitize(item, depth + 1)
        return result
    if isinstance(value, list):
        return [sanitize(item, depth + 1) for item in value]
    return safe(value)


def preview(data):
    """Redact complete JSON before clipping; omit credential-bearing plain text."""
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        maximum = (PREVIEW_BYTES + 1) // 3
        return data[:maximum].hex(' '), 'hex', len(data) > maximum
    try:
        value = json.loads(text)
        # Repeated JSON keys are collapsed deliberately before storing any content.
        text = json.dumps(sanitize(value), ensure_ascii=False, indent=2, allow_nan=False)
        encoding = 'json'
    except (ValueError, RecursionError):
        # Key/value text with unknown framing cannot be reliably parsed for secrets.
        if PRIVATE_FIELD.search(text):
            text = '[检测到凭证字段，非 JSON 内容已省略]'
        else:
            text = safe(text)
        encoding = 'text'
    encoded = text.encode('utf-8', errors='replace')
    clipped = encoded[:PREVIEW_BYTES].decode('utf-8', errors='ignore')
    return clipped, encoding, len(encoded) > PREVIEW_BYTES


class ReceiverServer(uvicorn.Server):
    def capture_signals(self):
        # The parent API server owns process signals.
        return nullcontext()


class DatagramReceiver(asyncio.DatagramProtocol):
    def __init__(self, monitor):
        self.monitor = monitor

    def datagram_received(self, data, addr):
        self.monitor.record(data, addr)


class PortMonitor:
    def __init__(self):
        self.rows = deque(maxlen=CAPACITY)
        self.sequence = 0
        self.total = 0
        self.evicted = 0
        self.buffer_id = uuid4().hex
        self.cleared_through = 0
        self.port = 8083
        self.host = '0.0.0.0'
        self.protocol = 'http'
        self.running = False
        self.lock = asyncio.Lock()
        self.listener = None
        self.http_server = None
        self.http_task = None
        self.clients = set()
        self.handlers = set()
        self.receiver = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.receiver.add_api_route('/{path:path}', self.receive_http,
                                    methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'HEAD'])

    def state(self):
        return dict(buffer_id=self.buffer_id, running=self.running, host=self.host, port=self.port, protocol=self.protocol,
                    capacity=CAPACITY, retained=len(self.rows), total=self.total, evicted=self.evicted,
                    preview_bytes=PREVIEW_BYTES, http_body_limit=HTTP_BODY_LIMIT, clients=len(self.clients))

    def record(self, data, peer, **metadata):
        content, encoding, truncated = preview(data)
        self.sequence += 1
        self.total += 1
        if len(self.rows) == CAPACITY:
            self.evicted += 1
        self.rows.append(dict(id=self.sequence, received_at=datetime.now(timezone.utc).isoformat(),
                              protocol=metadata.pop('protocol', self.protocol), port=metadata.pop('port', self.port), source=f'{peer[0]}:{peer[1]}' if peer else 'unknown',
                              size=len(data), content=content, encoding=encoding, truncated=truncated, **metadata))

    def messages(self, after=0, limit=100, query='', buffer_id=''):
        if (buffer_id and buffer_id != self.buffer_id) or after > self.sequence:
            after = self.cleared_through
        after = max(after, self.cleared_through)
        matches = [row for row in self.rows if row['id'] > after and
                   (not query or query.casefold() in json.dumps(row, ensure_ascii=False).casefold())]
        # Latest page only; explicitly report gaps instead of silently losing a burst.
        page = matches[-limit:]
        return dict(state=self.state(), messages=page, cursor=self.sequence,
                    missed=max(0, (self.rows[0]['id'] - after - 1) if self.rows else 0) + max(0, len(matches) - limit))

    def clear(self):
        self.rows.clear()
        self.total = self.evicted = 0
        self.cleared_through = self.sequence
        self.buffer_id = uuid4().hex

    async def receive_http(self, request: Request):
        body = bytearray()
        too_large = False
        try:
            async with asyncio.timeout(10):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > HTTP_BODY_LIMIT:
                        too_large = True
                        break
                    body.extend(chunk)
        except TimeoutError:
            return JSONResponse({'accepted': False, 'error': 'receive_timeout'}, status_code=408,
                                headers={'Connection': 'close'})
        except Exception:
            return JSONResponse({'accepted': False, 'error': 'incomplete_request'}, status_code=400)
        status = 413 if too_large else 200
        try:
            query = sanitize(dict(parse_qsl(request.url.query[:4096], max_num_fields=100)))
        except ValueError:
            query = {'notice': '查询参数过多，已省略'}
        self.record(bytes(body) if not too_large else b'',
                    (request.client.host, request.client.port) if request.client else None,
                    method=request.method, path=safe(request.url.path[:1024]), query=query,
                    content_type=safe(request.headers.get('content-type', '')[:128]), status=status,
                    note='请求体超过 64 KiB，未保存' if too_large else '')
        return JSONResponse({'accepted': not too_large, 'debug_only': True}, status_code=status,
                            headers={'Cache-Control': 'no-store', 'Connection': 'close'})

    async def receive_tcp(self, reader, writer):
        if not self.running or len(self.clients) >= 32:
            writer.close()
            await writer.wait_closed()
            return
        self.clients.add(writer)
        task = asyncio.current_task()
        self.handlers.add(task)
        try:
            while self.running:
                async with asyncio.timeout(60):
                    data = await reader.read(PREVIEW_BYTES)
                if not data:
                    break
                self.record(data, writer.get_extra_info('peername'), note='TCP 字节流分块，非应用消息边界')
        except (TimeoutError, ConnectionError):
            pass
        finally:
            self.clients.discard(writer)
            self.handlers.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

    async def start(self, protocol, host, port):
        async with self.lock:
            if self.running:
                if (protocol, host, port) == (self.protocol, self.host, self.port):
                    return self.state()
                raise APIError(409, 'DEBUG_ALREADY_LISTENING', '请先停止当前监听，再更改协议或端口')
            sock = None
            try:
                # Bind before starting Uvicorn so address conflicts cannot sys.exit the API.
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM if protocol == 'udp' else socket.SOCK_STREAM)
                if protocol != 'udp':
                    # Allow restart after accepted connections enter TIME_WAIT.
                    # This does not enable sharing an already listening socket.
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.setblocking(False)
                sock.bind((host, port))
                if protocol != 'udp':
                    sock.listen(32)
                self.protocol, self.host, self.port = protocol, host, sock.getsockname()[1]
                self.running = True
                if protocol == 'udp':
                    self.listener, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                        lambda: DatagramReceiver(self), sock=sock)
                elif protocol == 'tcp':
                    self.listener = await asyncio.start_server(self.receive_tcp, sock=sock, limit=PREVIEW_BYTES)
                else:
                    config = uvicorn.Config(self.receiver, host=host, port=self.port, lifespan='off', ws='none',
                                            access_log=False, log_config=None, proxy_headers=False,
                                            limit_concurrency=32, timeout_keep_alive=2, timeout_graceful_shutdown=1)
                    self.http_server = ReceiverServer(config)
                    self.http_task = asyncio.create_task(self.http_server.serve(sockets=[sock]))
                    async with asyncio.timeout(5):
                        while not self.http_server.started:
                            if self.http_task.done():
                                await self.http_task
                                raise RuntimeError('Receiver stopped during startup')
                            await asyncio.sleep(.01)
                return self.state()
            except (OSError, TimeoutError, RuntimeError):
                self.running = False
                if self.http_task:
                    self.http_server.should_exit = True
                    self.http_task.cancel()
                    await asyncio.gather(self.http_task, return_exceptions=True)
                    self.http_task = self.http_server = None
                if sock is not None:
                    sock.close()
                raise APIError(409, 'DEBUG_PORT_UNAVAILABLE', '无法监听此端口，请检查端口是否被占用或缺少权限') from None

    async def stop(self):
        async with self.lock:
            self.running = False
            if self.listener is not None:
                self.listener.close()
                if hasattr(self.listener, 'wait_closed'):
                    await self.listener.wait_closed()
                self.listener = None
            for writer in tuple(self.clients):
                writer.close()
            tasks = tuple(self.handlers)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if self.http_task is not None:
                self.http_server.should_exit = True
                await self.http_task
                self.http_task = self.http_server = None
            return self.state()


monitor = PortMonitor()
