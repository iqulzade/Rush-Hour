"""Run the app on 127.0.0.1:8000 with the secrets from web-server/secrets/dev.env.

    web-server\\.venv\\Scripts\\python web-server\\tools\\run_app.py

The file is read into this process's environment and never printed (rule 7). Create
it once with tools/make_dev_secrets.py.
"""

import logging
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
    import uvicorn

    os.chdir(WEB)                       # the app runs from web-server/, which has no .env
    sys.path.insert(0, str(WEB))
    load_secrets()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # limit_concurrency: beyond 400 open connections uvicorn answers 503, so a flood of
    # streams cannot exhaust the server (a class needs about 2 per phone).
    uvicorn.run("app.main:create_app", factory=True, host="127.0.0.1", port=8000, workers=1,
                access_log=False, log_config=None, limit_concurrency=400)


if __name__ == "__main__":
    main()
