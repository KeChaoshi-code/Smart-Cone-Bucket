"""Generate local database configuration exclusively; never print secrets."""

from pathlib import Path
import argparse
import getpass
import os
import re
import secrets
import sys
from urllib.parse import urlsplit


def external_database_url() -> str:
    if sys.stdin.isatty():
        value = getpass.getpass("PostgreSQL URL (hidden): ")
    else:
        value = sys.stdin.readline(8193).rstrip("\r\n")
    try:
        uri = urlsplit(value)
        if (len(value) > 8192 or re.search(r"[\s\x00-\x1f\x7f]", value)
                or uri.scheme not in {"postgresql", "postgresql+psycopg"}
                or not uri.hostname or not uri.username or uri.password is None
                or len(uri.path) < 2 or "#" in value
                or re.search(r"%(?![0-9a-fA-F]{2})", value)
                or (uri.port is not None and not 1 <= uri.port <= 65535)):
            raise ValueError()
    except ValueError:
        raise SystemExit("Invalid PostgreSQL URL; no configuration written. Encode reserved password characters in the URL.") from None
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description="Create private configuration without overwriting an existing file.")
    parser.add_argument("--external-database", action="store_true", help="Read an existing PostgreSQL URL securely; generate a new JWT key without creating a database.")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if (root / ".env").exists() or (root / ".env").is_symlink():
        raise SystemExit(".env already exists; left unchanged")
    password = "" if args.external_database else secrets.token_hex(32)
    database_url = external_database_url() if args.external_database else f"postgresql+psycopg://risk_user:{password}@127.0.0.1:5433/risk_incident"
    content = (root / ".env.example").read_text(encoding="utf-8")
    content = content.replace("POSTGRES_PASSWORD=\n", f"POSTGRES_PASSWORD={password}\n")
    content = content.replace("DATABASE_URL=\n", f"DATABASE_URL={database_url}\n")
    content = content.replace("SECRET_KEY=\n", f"SECRET_KEY={secrets.token_hex(32)}\n")
    try:
        fd = os.open(root / ".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise SystemExit(".env already exists; left unchanged") from None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    print("Created .env with mode 0600. Credentials were not printed.")


if __name__ == "__main__":
    main()
