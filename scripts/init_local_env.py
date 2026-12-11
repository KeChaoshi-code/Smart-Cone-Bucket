"""Generate local database configuration exclusively; never print secrets."""

from pathlib import Path
import os
import secrets


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    password = secrets.token_hex(32)
    content = (root / ".env.example").read_text(encoding="utf-8")
    content = content.replace("POSTGRES_PASSWORD=\n", f"POSTGRES_PASSWORD={password}\n")
    content = content.replace("DATABASE_URL=\n", f"DATABASE_URL=postgresql+psycopg://risk_user:{password}@127.0.0.1:5433/risk_incident\n")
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
