"""Lazy engine and request-scoped sessions; services own explicit commits."""

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from fastapi import Request

from app.core.config import get_database_url
from app.core.errors import APIError


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return create_engine(
        get_database_url(), pool_pre_ping=True, echo=False,
        connect_args={"connect_timeout": 5, "options": "-c timezone=UTC"},
        hide_parameters=True,
    )


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def get_db(request: Request) -> Iterator[Session]:
    try:
        factory = get_session_factory()
    except ValueError:
        raise APIError(503, "DATABASE_NOT_CONFIGURED", "数据库连接配置未完成") from None
    with factory() as session:
        try:
            yield session
        except Exception as error:
            session.rollback()
            if session.info.get('actor'):
                from app.services.audit import record
                route=getattr(request.scope.get('route'),'path',None)
                try:
                    record(session,'rejected_request' if getattr(error,'status',500)<500 else 'failed_request',
                           'request',result='rejected' if getattr(error,'status',500)<500 else 'failed',
                           details={'route':route,'error_code':getattr(error,'code',type(error).__name__)})
                    session.commit()
                except Exception:
                    session.rollback()
            raise
