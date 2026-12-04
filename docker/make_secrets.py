"""The Docker demo's secrets, made once into a Docker volume (never into the repo).

The NATS passwords of agent, app and admin, the admin token and the cookie key, as
KEY=value lines in /secrets/rush.env, which the other services read at start. Each start it
prints where the pages are and the admin page's token: the demo answers on this computer
only (compose.yaml), and the token is yours to sign in with.
"""

import os
import secrets
from pathlib import Path

FILE = Path(os.environ.get("SECRETS_FILE", "/secrets/rush.env"))
MAKE = {                                            # lengths as app/config.py requires them
    "NATS_AGENT_PASSWORD": lambda: secrets.token_hex(16),
    "NATS_APP_PASSWORD": lambda: secrets.token_hex(16),
    "NATS_ADMIN_PASSWORD": lambda: secrets.token_hex(16),
    "RUSH_ADMIN_TOKEN": lambda: secrets.token_hex(24),
    "RUSH_COOKIE_KEY": lambda: secrets.token_hex(32),
}


def read(path):
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").split())


def main():
    if not FILE.exists():
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text("".join(f"{key}={make()}\n" for key, make in MAKE.items()), encoding="utf-8")
        FILE.chmod(0o600)
        print("New secrets made for this demo.")
    port = os.environ.get("RUSH_PORT", "8000")
    print(f"Student page: http://127.0.0.1:{port}/")
    print(f"Admin page:   http://127.0.0.1:{port}/admin/   token: {read(FILE)['RUSH_ADMIN_TOKEN']}")


if __name__ == "__main__":
    main()
