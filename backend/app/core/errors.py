"""Consistent errors without request values, database details or credentials."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str, detail=None):
        self.status, self.code, self.message = status, code, message
        self.detail = detail


def payload(code: str, message: str, details=None):
    return {"error": {"code": code, "message": message, "details": details or []}}


def register_errors(app: FastAPI) -> None:
    @app.exception_handler(APIError)
    async def api_error(request: Request, error: APIError):
        headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else None
        content = payload(error.code, error.message)
        if error.detail is not None:
            content['error']['detail'] = error.detail
        return JSONResponse(status_code=error.status, content=content, headers=headers)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        messages = {400: "请求无效", 401: "身份验证失败", 403: "无操作权限", 404: "资源不存在", 405: "请求方法不允许", 409: "资源冲突"}
        return JSONResponse(status_code=error.status_code, content=payload(f"HTTP_{error.status_code}", messages.get(error.status_code, "请求失败")), headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        # Pydantic errors contain input/ctx: never echo those (login passwords etc.).
        details = [{"field": ".".join(str(part) for part in item["loc"]), "type": item["type"]} for item in error.errors()]
        return JSONResponse(status_code=422, content=payload("VALIDATION_ERROR", "请求字段校验失败", details))

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception):
        return JSONResponse(status_code=500, content=payload("INTERNAL_ERROR", "服务内部错误"))


def register_database_errors(app: FastAPI) -> None:
    from sqlalchemy.exc import IntegrityError, OperationalError, TimeoutError as DatabaseTimeout

    @app.exception_handler(IntegrityError)
    async def integrity_error(request: Request, error: IntegrityError):
        return JSONResponse(status_code=409, content=payload("DATABASE_CONFLICT", "编号重复或数据库约束冲突"))

    @app.exception_handler(OperationalError)
    @app.exception_handler(DatabaseTimeout)
    async def unavailable_database(request: Request, error: OperationalError | DatabaseTimeout):
        return JSONResponse(status_code=503, content=payload("DATABASE_UNAVAILABLE", "数据库服务暂不可用"))
