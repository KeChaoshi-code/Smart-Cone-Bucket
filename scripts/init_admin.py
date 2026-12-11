"""Interactive first-admin creation: no default password and no CLI secret."""

import argparse
from getpass import getpass
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" if (ROOT / "backend").is_dir() else ROOT))


def main():
    parser = argparse.ArgumentParser(description="Initialize the first Web administrator")
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    username = args.username.strip()
    if not 1 <= len(username) <= 64:
        raise SystemExit("Username must contain 1–64 characters")
    if not sys.stdin.isatty():
        raise SystemExit("Use an interactive terminal; password input must not be echoed")
    from app.core.security import PASSWORD_MIN_LENGTH
    from app.db.session import get_session_factory
    from app.schemas.users import FirstAdminCreate
    from app.services.users import initialize_first_admin, initialization_required
    from app.core.errors import APIError
    try:
        with get_session_factory()() as db:
            if not initialization_required(db):
                raise SystemExit("Accounts already exist; use an existing administrator. No user changed")
            password = getpass(f"New admin password (at least {PASSWORD_MIN_LENGTH} characters): ")
            confirm = getpass("Confirm password: ")
            data = FirstAdminCreate(username=username,password=password,confirm_password=confirm)
            initialize_first_admin(db,data)
    except APIError:
        raise SystemExit("Initialization already completed; no account changed.") from None
    except Exception:
        raise SystemExit("Admin initialization failed; check input, database configuration and migrations. Credentials withheld.") from None
    print("Administrator created. No password or token was printed.")


if __name__ == "__main__":
    main()
