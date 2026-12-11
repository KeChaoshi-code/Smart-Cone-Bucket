import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock
import time
from uuid import uuid4

from fastapi.encoders import jsonable_encoder


@dataclass(eq=False)
class Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue
    expires_at: float
    closing: bool = False
    user_id: int | None = None
    global_access: bool = True
    binding_id: int | None = None
    sequence: int = 0
    stream_id: str = ''


class RealtimeHub:
    """Thread-safe bridge from sync REST routes to bounded async send queues."""
    def __init__(self):
        self._lock = Lock()
        self._clients = set()
        self.sequence = 0
        self.stream_id = uuid4().hex

    def register(self, expires_at, *, user_id=None, global_access=True, binding_id=None):
        client = Subscriber(asyncio.get_running_loop(), asyncio.Queue(maxsize=128), expires_at,
                            user_id=user_id, global_access=global_access, binding_id=binding_id,
                            stream_id=self.stream_id if global_access else uuid4().hex)
        with self._lock:
            self._clients.add(client)
        return client

    def unregister(self, client):
        with self._lock:
            self._clients.discard(client)

    @staticmethod
    def enqueue(client, message):
        if client.closing:
            return
        if client.queue.full():
            client.closing = True
            while not client.queue.empty():
                client.queue.get_nowait()
            client.queue.put_nowait(None)  # Close slow client; reconnect and resync.
        elif message is None or time.time() < client.expires_at:
            if message is not None and not client.global_access and message.get('type') != 'pong':
                client.sequence += 1
                message = {**message, 'sequence': client.sequence, 'stream_id': client.stream_id}
            client.queue.put_nowait(message)

    def publish(self, kind, data):
        with self._lock:
            self.sequence += 1
            message = jsonable_encoder({'type': kind, 'timestamp': datetime.now(timezone.utc), 'data': data, 'sequence': self.sequence, 'stream_id': self.stream_id})
            for client in list(self._clients):
                if not client.global_access:
                    continue
                try:
                    client.loop.call_soon_threadsafe(self.enqueue, client, message)
                except RuntimeError:
                    self._clients.discard(client)
        return message

    def publish_to_user(self, user_id, kind, data, *, binding_id=None):
        message = jsonable_encoder({'type': kind, 'timestamp': datetime.now(timezone.utc), 'data': data})
        with self._lock:
            for client in list(self._clients):
                if client.global_access or client.user_id != user_id or binding_id is not None and client.binding_id != binding_id:
                    continue
                try:
                    client.loop.call_soon_threadsafe(self.enqueue, client, message)
                except RuntimeError:
                    self._clients.discard(client)

    @staticmethod
    def close(client):
        client.closing = True
        while not client.queue.empty():
            client.queue.get_nowait()
        client.queue.put_nowait(None)

    def close_user(self, user_id):
        with self._lock:
            for client in list(self._clients):
                if client.user_id == user_id:
                    try:
                        client.loop.call_soon_threadsafe(self.close, client)
                    except RuntimeError:
                        self._clients.discard(client)


hub = RealtimeHub()
