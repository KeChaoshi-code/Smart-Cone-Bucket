"""Append a random signing key once, preserving database credentials."""

import fcntl
import os
from pathlib import Path
import secrets


def main():
    path = Path(__file__).resolve().parents[1] / ".env"
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        raise SystemExit("Create .env using init_local_env.py first") from None
    with os.fdopen(fd, "r+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        content = handle.read()
        matches = [line.split("=", 1)[1] for line in content.splitlines() if line.startswith("SECRET_KEY=")]
        if matches:
            if len(matches) != 1 or len(matches[0].encode()) < 32:
                raise SystemExit("Existing SECRET_KEY is empty, duplicated or too short; left unchanged")
            print("Existing signing key preserved.")
            return
        os.fchmod(handle.fileno(), 0o600)
        handle.write(("\n" if content and not content.endswith("\n") else "") + "SECRET_KEY=" + secrets.token_hex(32) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    print("Added signing key to .env. No credentials were printed.")


if __name__ == "__main__":
    main()
