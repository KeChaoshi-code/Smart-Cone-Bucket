"""Admin control plane for the independent debug listener."""
from typing import Annotated, Literal
from fastapi import APIRouter, Query, Response
from pydantic import Field
from app.api.dependencies import Admin
from app.schemas.api import Input
from app.schemas.port_debug import DebugBatch, DebugState
from app.services.port_debug import monitor
from app.services.business_trace import business_monitor

router = APIRouter(prefix='/api/v1/port-debug', tags=['port-debug'])


class Listen(Input):
    protocol: Literal['http', 'tcp', 'udp'] = 'http'
    host: Literal['0.0.0.0', '127.0.0.1'] = '0.0.0.0'
    port: Annotated[int, Field(strict=True, ge=1024, le=65535)] = 8083


@router.get('', response_model=DebugState)
async def state(admin: Admin, response: Response, source: Literal['receiver', 'business'] = 'receiver'):
    response.headers['Cache-Control'] = 'no-store'
    return (business_monitor if source == 'business' else monitor).state()


@router.post('/start', response_model=DebugState)
async def start(data: Listen, admin: Admin, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return await monitor.start(data.protocol, data.host, data.port)


@router.post('/stop', response_model=DebugState)
async def stop(admin: Admin, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return await monitor.stop()


@router.get('/messages', response_model=DebugBatch, response_model_exclude_none=True)
async def messages(admin: Admin, response: Response,
                   after: Annotated[int, Query(ge=0)] = 0,
                   limit: Annotated[int, Query(ge=1, le=500)] = 100,
                   query: Annotated[str, Query(max_length=100)] = '',
                   buffer_id: Annotated[str, Query(max_length=32)] = '',
                   source: Literal['receiver', 'business'] = 'receiver'):
    response.headers['Cache-Control'] = 'no-store'
    return (business_monitor if source == 'business' else monitor).messages(after, limit, query.strip(), buffer_id)


@router.delete('/messages', status_code=204)
async def clear(admin: Admin, source: Literal['receiver', 'business'] = 'receiver'):
    (business_monitor if source == 'business' else monitor).clear()
