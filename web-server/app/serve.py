"""Run the app under uvicorn, the same way as the service and locally.

    python -m app.serve          the Windows service rush-app (its settings are in its environment)
    tools/run_app.py             a local run (the secrets come from secrets/dev.env)

It listens on 127.0.0.1. Only the Docker demo sets RUSH_BIND=0.0.0.0 inside its container,
whose port Docker then offers on the host's 127.0.0.1 alone (compose.yaml).
"""

import logging
import os
import socket
import sys


def bind_host():
    return os.environ.get("RUSH_BIND", "127.0.0.1")


def options(port):
    return {
        "factory": True, "host": bind_host(), "port": port, "workers": 1,     # one authority for the game
        "access_log": False, "log_config": None, "server_header": False,
        # Beyond 400 open connections uvicorn answers 503, so a flood of streams cannot
        # exhaust the server (a class needs about 2 per phone).
        "limit_concurrency": 400,
        # Off: security.client_ip() reads Cloudflare's own header, which visitors cannot
        # forge; X-Forwarded-For starts with whatever the visitor sends.
        "proxy_headers": False,
        "timeout_graceful_shutdown": 5,       # open streams would hold up a stop for ever
    }


def require_free(port):
    """uvicorn starts the app before it binds the port, so a second app would already take
    events from the stream before it fails. Refuse first."""
    with socket.socket() as s:
        try:
            s.bind((bind_host(), port))
        except OSError:
            sys.exit(f"port {port} is in use (by the service rush-app?)")


def serve(port=8000):
    import uvicorn

    require_free(port)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run("app.main:create_app", **options(port))


if __name__ == "__main__":
    serve()
