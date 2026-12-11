"""Shared database configuration; never log the connection URL."""

import os
from pathlib import Path
import shlex

from sqlalchemy.engine import URL, make_url

ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


def _file_setting(name: str) -> str:
    """Read the single literal setting without executing shell or expanding secrets."""
    if not ENV_FILE.is_file():
        return ""
    result = ""
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, value = line.partition("=")
        if separator and key.strip() == name:
            try:
                values = shlex.split(value, comments=True, posix=True)
            except ValueError:
                raise ValueError(f"{name} has invalid quoting in .env") from None
            if len(values) > 1:
                raise ValueError(f"{name} must be one literal value in .env")
            result = values[0] if values else ""
    return result


def get_setting(name: str) -> str:
    if name not in {"DATABASE_URL", "SECRET_KEY", "BINDING_CODE_KEY"}:
        raise ValueError("Unsupported configuration setting")
    return os.environ[name] if name in os.environ else _file_setting(name)


def get_database_url() -> URL:
    raw = get_setting("DATABASE_URL").strip()
    if not raw:
        raise ValueError("DATABASE_URL must be set in the process environment or project .env")
    try:
        url = make_url(raw)
    except Exception:
        raise ValueError("DATABASE_URL is not a valid connection URL") from None
    if url.drivername != "postgresql+psycopg" or not url.database:
        raise ValueError("DATABASE_URL must use postgresql+psycopg and name a database")
    return url


def api_docs_enabled() -> bool:
    value = os.environ.get("API_DOCS_ENABLED")
    if value is None:
        value = _file_setting("API_DOCS_ENABLED") or "true"
    if value.lower() not in {"true", "false", "1", "0"}:
        raise ValueError("API_DOCS_ENABLED must be true or false")
    return value.lower() in {"true", "1"}
