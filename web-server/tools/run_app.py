"""Run the app on 127.0.0.1 with the secrets from web-server/secrets/dev.env.

    web-server\\.venv\\Scripts\\python web-server\\tools\\run_app.py [--port 8000]

The file is read into this process's environment and never printed (rule 7). Create
it once with tools/make_dev_secrets.py. Next to the service rush-app, which has port
8000, use --port 8001: a local run has its own durable consumer and its own database.
"""

import argparse
import os
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parents[1]
SECRETS = WEB / "secrets" / "dev.env"


def load_secrets(path=SECRETS):
    """Put the KEY=value lines of `path` into os.environ, without showing them."""
    if not path.is_file():
        sys.exit(f"{path} is missing: run tools/make_dev_secrets.py first")
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ[key.strip()] = value.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    os.chdir(WEB)                       # the app runs from web-server/, which has no .env
    sys.path.insert(0, str(WEB))
    from app.serve import serve
    load_secrets()
    serve(args.port)


if __name__ == "__main__":
    main()
