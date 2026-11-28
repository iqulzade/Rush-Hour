"""Service mode (step 4b): the app behind Cloudflare answers only its two names, the public one
and 127.0.0.1. Admin routes exist only on 127.0.0.1, which only a program on the server itself
sends, and never for a request that came through Cloudflare. Local runs (no names set) behave
as before."""

import socket

import pytest
from check_online import TRICKS
from conftest import AUTH, TOKEN, ready
from fastapi.testclient import TestClient

from app import config, security, serve
from app.config import ConfigError, Settings
from app.main import create_app

PUBLIC, ADMIN = "rush.test", "127.0.0.1"                 # the admin name as deploy/web.ps1 sets it
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
# Headers that Cloudflare adds to every request it passes on; a visitor cannot remove them.
CLOUDFLARE = ({"CF-Connecting-IP": "203.0.113.9"}, {"CF-Ray": "8e2c0b7a9f1d4c3b-AMS"},
              {"cf-visitor": '{"scheme":"https"}'}, {"Cf-Access-Jwt-Assertion": "x.y.z"})
SECRETS = {"NATS_APP_PASSWORD": "p" * 20, "RUSH_ADMIN_TOKEN": TOKEN, "RUSH_COOKIE_KEY": "ab" * 32}


@pytest.fixture
def service(tmp_path, clock):
    settings = Settings(nats_password="p" * 20, admin_token=TOKEN, cookie_key=bytes(range(32)),
                        db_path=tmp_path / "rush.db", cookie_secure=True, public_host=PUBLIC,
                        admin_host=ADMIN, durable="rush-service")
    app = create_app(settings, clock_us=clock, background=False)
    ready(app.state.game)
    with TestClient(app) as client:
        yield client


def ask(client, path, host, method="GET", **kwargs):
    return client.request(method, f"http://{host}{path}", **kwargs)


# ---- names ------------------------------------------------------------------------------

@pytest.mark.parametrize("host, status", [(PUBLIC, 200), (ADMIN, 200), (f"{ADMIN}:8000", 200),
                                          ("evil.test", 400), ("rush-admin.test", 400), ("localhost", 400),
                                          ("10.13.2.3", 400), ("[::1]:8000", 400), (f"x.{PUBLIC}", 400)])
def test_only_the_two_names_are_answered(service, host, status):
    r = ask(service, "/api/state", host)
    assert r.status_code == status
    assert r.headers["x-content-type-options"] == "nosniff"        # refusals carry the headers too


def test_local_runs_answer_any_name_and_have_no_hsts(make_app):
    with TestClient(make_app()) as client:
        for host in ("127.0.0.1:8000", "localhost", "testserver"):
            r = ask(client, "/api/state", host)
            assert r.status_code == 200 and "strict-transport-security" not in r.headers
        assert ask(client, "/api/admin/status", "127.0.0.1", headers=AUTH).status_code == 200


# ---- admin only on the admin name ----------------------------------------------------------

def admin_paths(app):
    return sorted({r.path for r in app.routes if r.path.startswith("/api/admin")})


def uses_require_admin(route):
    found, todo = False, [getattr(route, "dependant", None)]
    while todo:
        d = todo.pop()
        if d is not None:
            found = found or d.call is security.require_admin
            todo += d.dependencies
    return found


def test_every_route_with_the_admin_check_is_under_api_admin(service):
    """The name rule goes by that path, so no admin route may live anywhere else."""
    routes = [r for r in service.app.routes if hasattr(r, "dependant")]
    assert {r.path for r in routes if uses_require_admin(r)} == set(admin_paths(service.app))
    assert len(admin_paths(service.app)) >= 6


def test_admin_routes_do_not_exist_on_the_public_name(service):
    """404 for every method, even with the right token: nothing tells that they exist."""
    for path in admin_paths(service.app):
        for method in METHODS:
            r = ask(service, path, PUBLIC, method, headers=AUTH)
            assert r.status_code == 404, (method, path, r.status_code)
    missing = ask(service, "/api/nothing", PUBLIC)
    assert ask(service, "/api/admin/status", PUBLIC, headers=AUTH).json() == missing.json()


@pytest.mark.parametrize("path", TRICKS)
def test_odd_urls_do_not_reach_admin_routes_on_the_public_name(service, path):
    r = ask(service, path, PUBLIC, headers=AUTH, follow_redirects=False)
    assert r.status_code in (404, 307) and "pin" not in r.text
    if r.status_code == 307:                                       # a redirect to the plain path:
        assert service.get(r.headers["location"], headers=AUTH).status_code == 404


def test_the_admin_name_needs_the_token(service):
    assert ask(service, "/api/admin/status", ADMIN).status_code == 401
    assert ask(service, "/api/admin/status", ADMIN, headers={"Authorization": "Bearer x"}).status_code == 401
    r = ask(service, "/api/admin/status", ADMIN, headers=AUTH)
    assert r.status_code == 200 and r.json()["state"] == "lobby"
    assert ask(service, "/api/admin/status", f"{ADMIN}:8000", headers=AUTH).status_code == 200
    assert ask(service, "/api/admin/start", ADMIN, "POST", headers=AUTH).json()["state"] == "running"


@pytest.mark.parametrize("cloudflare", CLOUDFLARE)
def test_admin_routes_do_not_exist_for_what_came_through_cloudflare(service, cloudflare):
    """Even on the admin name and with the right token: a tunnel that passed such a name on
    (ours by mistake, or the other project's on this server) still reaches no admin route."""
    missing = ask(service, "/api/nothing", PUBLIC).json()
    for host in (ADMIN, f"{ADMIN}:8000"):
        for path in admin_paths(service.app):
            for method in METHODS:
                r = ask(service, path, host, method, headers={**AUTH, **cloudflare})
                assert r.status_code == 404, (host, method, path, r.status_code)
        assert ask(service, "/api/admin/status", host, headers={**AUTH, **cloudflare}).json() == missing
    assert ask(service, "/api/admin/status", ADMIN, headers=AUTH).status_code == 200      # still there
    assert ask(service, "/api/state", PUBLIC, headers=cloudflare).status_code == 200      # players pass


# ---- HTTPS ------------------------------------------------------------------------------------

def test_hsts_and_the_secure_cookie_in_service_mode_only(service, make_app):
    pin = ask(service, "/api/admin/status", ADMIN, headers=AUTH).json()["pin"]
    r = ask(service, "/api/join", PUBLIC, "POST", json={"pin": pin, "nickname": "Ayla"})
    cookie = r.headers["set-cookie"]
    assert r.status_code == 200 and r.headers["strict-transport-security"] == "max-age=86400"
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie
    with TestClient(make_app()) as local:
        pin = local.get("/api/admin/status", headers=AUTH).json()["pin"]
        r = local.post("/api/join", json={"pin": pin, "nickname": "Kamal"})
        assert "Secure" not in r.headers["set-cookie"] and "strict-transport-security" not in r.headers


# ---- settings ---------------------------------------------------------------------------------

def set_env(monkeypatch, **values):
    for key in ("RUSH_COOKIE_SECURE", "RUSH_PUBLIC_HOST", "RUSH_ADMIN_HOST", "RUSH_DURABLE", "RUSH_DB"):
        monkeypatch.delenv(key, raising=False)
    for key, value in {**SECRETS, **values}.items():
        monkeypatch.setenv(key, value)


def test_local_settings(monkeypatch):
    set_env(monkeypatch)
    s = config.from_env()
    assert (s.durable, s.cookie_secure, s.public_host, s.admin_host) == ("rush-app", False, "", "")


def test_service_settings(monkeypatch):
    set_env(monkeypatch, RUSH_COOKIE_SECURE="1", RUSH_PUBLIC_HOST="Rush.Test", RUSH_ADMIN_HOST=ADMIN,
            RUSH_DURABLE="rush-service")
    s = config.from_env()
    assert (s.durable, s.cookie_secure, s.public_host, s.admin_host) == ("rush-service", True, PUBLIC, ADMIN)


@pytest.mark.parametrize("values", [
    {"RUSH_COOKIE_SECURE": "1"},                                              # no names: would answer all
    {"RUSH_COOKIE_SECURE": "1", "RUSH_PUBLIC_HOST": PUBLIC},
    {"RUSH_COOKIE_SECURE": "1", "RUSH_ADMIN_HOST": ADMIN},
    {"RUSH_PUBLIC_HOST": PUBLIC, "RUSH_ADMIN_HOST": ADMIN},                   # names, but no HTTPS
    {"RUSH_COOKIE_SECURE": "1", "RUSH_PUBLIC_HOST": PUBLIC, "RUSH_ADMIN_HOST": PUBLIC},   # one name
    {"RUSH_COOKIE_SECURE": "1", "RUSH_PUBLIC_HOST": "*", "RUSH_ADMIN_HOST": ADMIN},
    {"RUSH_COOKIE_SECURE": "1", "RUSH_PUBLIC_HOST": f"https://{PUBLIC}", "RUSH_ADMIN_HOST": ADMIN},
    {"RUSH_COOKIE_SECURE": "1", "RUSH_PUBLIC_HOST": f"{PUBLIC}:443", "RUSH_ADMIN_HOST": ADMIN},
    {"RUSH_COOKIE_SECURE": "1", "RUSH_PUBLIC_HOST": PUBLIC, "RUSH_ADMIN_HOST": f"{ADMIN}:8000"},
])
def test_half_a_service_configuration_is_refused(monkeypatch, values):
    set_env(monkeypatch, **values)
    with pytest.raises(ConfigError):
        config.from_env()


def test_ingest_uses_the_durable_of_the_settings(service, make_app):
    assert service.app.state.ingest.settings.durable == "rush-service"
    assert make_app().state.ingest.settings.durable == "rush-app"
    from app import ingest
    assert not hasattr(ingest, "DURABLE")                          # no fixed name left to use by mistake


# ---- how uvicorn runs ------------------------------------------------------------------------

def test_uvicorn_listens_locally_and_ignores_proxy_headers():
    o = serve.options(8000)
    assert (o["host"], o["port"], o["workers"]) == ("127.0.0.1", 8000, 1)
    assert o["limit_concurrency"] == 400 and o["timeout_graceful_shutdown"] == 5
    assert o["proxy_headers"] is False             # client_ip() takes Cloudflare's header instead
    assert o["server_header"] is False and o["access_log"] is False


def test_a_taken_port_is_refused_before_the_app_starts(monkeypatch):
    """uvicorn starts the app before it binds: without this check the app would already
    have taken events from the stream."""
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("the app was started"))
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        with pytest.raises(SystemExit) as err:
            serve.serve(taken.getsockname()[1])
    assert "in use" in str(err.value)


def test_a_free_port_runs_the_app(monkeypatch):
    import uvicorn
    ran = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: ran.append((a, k)))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    serve.serve(port)
    (target,), options = ran[0]
    assert target == "app.main:create_app" and options["factory"] is True and options["port"] == port


def test_the_client_ip_is_cloudflares_header():
    from starlette.requests import Request

    def request(peer, **headers):
        return Request({"type": "http", "client": (peer, 1),
                        "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]})
    assert security.client_ip(request("127.0.0.1", cf_connecting_ip="203.0.113.9",
                                      x_forwarded_for="198.51.100.1")) == "203.0.113.9"
    assert security.client_ip(request("127.0.0.1", x_forwarded_for="198.51.100.1")) == "127.0.0.1"
    assert security.client_ip(request("198.51.100.7", cf_connecting_ip="203.0.113.9")) == "198.51.100.7"
