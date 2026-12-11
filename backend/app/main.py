"""Application entry point: Phase 8 APIs, realtime and deterministic alarm worker."""

from fastapi import FastAPI
import asyncio
import os
from contextlib import asynccontextmanager
from app.api.routes import router
from app.api.realtime import router as realtime_router
from app.core.errors import register_database_errors, register_errors

@asynccontextmanager
async def lifespan(app):
    from app.services.alarm_worker import run
    from app.core.config import _file_setting
    stop=asyncio.Event()
    enabled=os.environ['ALARM_SWEEP_ENABLED'] if 'ALARM_SWEEP_ENABLED' in os.environ else _file_setting('ALARM_SWEEP_ENABLED') or 'true'
    task=asyncio.create_task(run(stop)) if enabled.lower() not in {'false','0'} else None
    from app.services.gateway_runtime import runtime
    try:
        await runtime.start()
        yield
    finally:
        await runtime.stop()
        from app.services.port_debug import monitor
        await monitor.stop()
        stop.set()
        if task is not None: await task


from app.core.config import api_docs_enabled

docs_enabled = api_docs_enabled()
app = FastAPI(docs_url="/docs" if docs_enabled else None, redoc_url="/redoc" if docs_enabled else None, openapi_url="/openapi.json" if docs_enabled else None, title="智警领航 · 道路风险事件平台", version="0.8.0", debug=False,lifespan=lifespan)
register_errors(app)
register_database_errors(app)
app.include_router(router)
app.include_router(realtime_router)
from app.api.triangle import router as triangle_router
app.include_router(triangle_router)
from app.api.users import router as users_router
app.include_router(users_router)
from app.api.cones import router as cones_router
app.include_router(cones_router)
from app.api.history import router as history_router
app.include_router(history_router)
from app.api.bindings import router as bindings_router
app.include_router(bindings_router)
from app.api.port_debug import router as port_debug_router
app.include_router(port_debug_router)
from app.api.gateway import router as gateway_router, console as gateway_console, install_protocol_errors
app.include_router(gateway_router)
app.include_router(gateway_console)
from app.api.product import router as product_router
app.include_router(product_router)
install_protocol_errors(app)
from app.services.business_trace import BusinessTraceMiddleware
app.add_middleware(BusinessTraceMiddleware, default_client_kind='web')


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "risk-incident-platform"}
