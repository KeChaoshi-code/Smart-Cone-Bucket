import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import time
from typing import Annotated

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool
import jwt
from sqlalchemy.exc import OperationalError, TimeoutError as DatabaseTimeout

from app.core.security import access_token_claims, decode_access_token
from app.db.session import get_session_factory
from app.models import User, DeviceBinding, Device
from sqlalchemy import select
from app.realtime.hub import hub

router = APIRouter()


@dataclass
class Principal:
    user_id: int
    expires_at: float
    global_access: bool = True
    binding_id: int | None = None


def get_ws_verifier():
    def verify(token):
        user_id = decode_access_token(token)
        # Signature and required claims were validated above; only extract exp.
        expiry = float(jwt.decode(token, options={'verify_signature': False})['exp'])
        with get_session_factory()() as db:
            user = db.get(User, user_id)
            if not user or not user.enabled or user.role not in {'admin', 'operator', 'viewer'}:
                raise ValueError('Web user unavailable')
            claims = access_token_claims(token)
            from app.core.accounts import require_account_client
            require_account_client(user, claims.get('client_type', 'web'))
            if claims.get('app_session'):
                from app.services.app_gateway import authenticate_claims
                authenticate_claims(db, claims)
            from app.services.bindings import has_binding_history
            restricted = access_token_claims(token).get('client_type') == 'app' or user.role != 'admin' and has_binding_history(db, user_id)
            binding_id = db.scalar(select(DeviceBinding.id).join(Device).where(
                DeviceBinding.user_id == user_id, DeviceBinding.binding_status == 'active', Device.enabled.is_(True))) if restricted else None
        return Principal(user_id, expiry, not restricted, binding_id)
    return verify


@router.websocket('/ws/realtime')
async def realtime(websocket: WebSocket, verify: Annotated[object, Depends(get_ws_verifier)]):
    defaults = ','.join(f'http://{host}:{port}' for host in ['127.0.0.1', 'localhost'] for port in [5173, 5174, 4173, 8080, 8081, 8000])
    allowed = {origin.strip() for origin in os.environ.get('WS_ALLOWED_ORIGINS', defaults).split(',') if origin.strip()}
    origin = websocket.headers.get('origin')
    if origin and origin not in allowed:
        await websocket.close(code=4403)
        return
    # Tokens in URLs are intentionally unsupported to avoid access-log leaks.
    if websocket.query_params:
        await websocket.close(code=4400)
        return
    await websocket.accept()
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=5)
        if len(raw) > 4096:
            raise ValueError('Authentication message too large')
        auth = json.loads(raw)
        if not isinstance(auth, dict) or set(auth) != {'type', 'token'} or auth['type'] != 'authenticate' or not isinstance(auth['token'], str):
            raise ValueError('Authentication required')
        token = auth['token']
        principal = await run_in_threadpool(verify, token)
    except WebSocketDisconnect:
        return
    except (OperationalError, DatabaseTimeout):
        await websocket.close(code=1013)
        return
    except Exception:
        await websocket.close(code=4401)
        return
    if principal.expires_at <= time.time():
        await websocket.close(code=4401)
        return
    client = hub.register(principal.expires_at, user_id=principal.user_id,
                          global_access=principal.global_access, binding_id=principal.binding_id)

    async def send():
        while True:
            message = await client.queue.get()
            if message is None:
                await websocket.close(code=1013)
                return
            if time.time() >= client.expires_at:
                await websocket.close(code=4401)
                return
            # Recheck globals too: an existing Web socket may have authenticated
            # immediately before its ordinary user completed the first binding.
            if message.get('type') != 'pong':
                try:
                    current = await run_in_threadpool(verify, token)
                    if current.global_access != principal.global_access or current.binding_id != principal.binding_id:
                        await websocket.close(code=1013)
                        return
                except Exception:
                    await websocket.close(code=1013)
                    return
            await websocket.send_json(message)

    async def receive():
        while True:
            frame = await websocket.receive()
            if frame['type'] == 'websocket.disconnect':
                return
            message = frame.get('text')
            if not isinstance(message, str):
                await websocket.close(code=4400)
                return
            try:
                valid_ping = len(message) <= 4096 and json.loads(message) == {'type': 'ping'}
            except ValueError:
                valid_ping = False
            if not valid_ping:
                await websocket.close(code=4400)
                return
            hub.enqueue(client, {'type': 'pong', 'timestamp': datetime.now(timezone.utc).isoformat(), 'data': {}})

    async def validate():
        while True:
            await asyncio.sleep(max(0, min(30, principal.expires_at - time.time())))
            try:
                if time.time() >= principal.expires_at:
                    raise ValueError('Token expired')
                current = await run_in_threadpool(verify, token)
                if (current.global_access, current.binding_id) != (principal.global_access, principal.binding_id):
                    await websocket.close(code=1013)
                    return
            except (OperationalError, DatabaseTimeout):
                await websocket.close(code=1013)
                return
            except Exception:
                await websocket.close(code=4401)
                return

    tasks = []
    try:
        await websocket.send_json({'type': 'ready', 'timestamp': datetime.now(timezone.utc).isoformat(), 'data': {'scope': 'global' if principal.global_access else 'user'}, 'stream_id': client.stream_id, 'sequence': hub.sequence if principal.global_access else client.sequence})
        tasks = [asyncio.create_task(fn()) for fn in [send, receive, validate]]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        hub.unregister(client)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
