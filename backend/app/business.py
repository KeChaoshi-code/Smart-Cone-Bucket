"""App and firmware public entry point on native port 8082."""
from fastapi import FastAPI
from app.core.errors import register_database_errors, register_errors
from app.api.gateway import router, install_protocol_errors
from app.api.app_gateway import router as app_router
from app.api.realtime import router as realtime_router
from app.services.business_trace import BusinessTraceMiddleware
from app.core.config import api_docs_enabled

enabled = api_docs_enabled()
app = FastAPI(title='智警领航 App / 设备接入', version='1.0.0', debug=False,
              docs_url='/docs' if enabled else None, redoc_url='/redoc' if enabled else None,
              openapi_url='/openapi.json' if enabled else None)
register_errors(app)
register_database_errors(app)
install_protocol_errors(app)
app.include_router(router)
app.include_router(app_router)
from app.api.deployments import router as deployments_router
app.include_router(deployments_router)
app.include_router(realtime_router)
app.add_middleware(BusinessTraceMiddleware, default_client_kind='app')


@app.get('/health')
def health():
    return {'status': 'ok', 'service': 'risk-incident-business-gateway', 'protocol': 'direct-json-v1'}
