"""Write web-server/secrets/dev.env once. Run by you, not by Claude; it shows no secret.

    web-server\\.venv\\Scripts\\python web-server\\tools\\make_dev_secrets.py [--force]

It asks for the NATS password of 'app', checks it by logging in to NATS, and writes it
together with a new admin token and cookie key. tools/run_app.py and tools/test_game.py
read the file; git ignores secrets/, and Claude never opens it.
"""

import argparse
import asyncio
import getpass
import secrets
import sys
from pathlib import Path

import nats

WEB = Path(__file__).resolve().parents[1]
SECRETS = WEB / "secrets" / "dev.env"
URL = "nats://10.13.2.3:4222"


async def quiet(_err):
    pass


async def can_log_in(password):
    try:
        nc = await nats.connect(URL, user="app", password=password, inbox_prefix="_INBOX_app",
                                allow_reconnect=False, connect_timeout=5, error_cb=quiet)
    except Exception:
        return False
    await nc.close()
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="replace an existing file")
    args = parser.parse_args()
    if SECRETS.exists() and not args.force:
        sys.exit(f"{SECRETS} already exists; use --force to replace it")
    password = getpass.getpass("NATS password for 'app': ")
    if not asyncio.run(can_log_in(password)):
        sys.exit("could not log in to NATS as 'app' with that password; nothing was written")
    SECRETS.parent.mkdir(exist_ok=True)
    SECRETS.write_text(f"NATS_APP_PASSWORD={password}\n"
                       f"RUSH_ADMIN_TOKEN={secrets.token_urlsafe(32)}\n"
                       f"RUSH_COOKIE_KEY={secrets.token_hex(32)}\n", encoding="utf-8")
    print(f"wrote {SECRETS}: 3 values, none shown")


if __name__ == "__main__":
    main()
