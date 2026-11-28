"""tools/check_online.py finds what it looks for: the real app in service mode behind a simulated
Cloudflare passes, and taking one protection away makes exactly the right check fail."""

import asyncio
import json
import time

import check_online as tool
import httpx
import pytest
from check_online import Answer, Report
from conftest import ready
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

PUBLIC, ADMIN = "rush.test", tool.ADMIN_NAME
ADDED = {"CF-Connecting-IP": "203.0.113.9", "CF-Ray": "8e2c0b7a9f1d4c3b-AMS"}    # by Cloudflare, always


class Cloudflare:
    """A Site whose requests pass a simulated Cloudflare and tunnel in front of the real app.
    Only the public name is routed to the tunnel: Cloudflare refuses every other name."""
    public, local = PUBLIC, False

    def __init__(self, app, fault=None):
        self.app, self.fault = app, fault

    def ask(self, host, path, method="GET", headers=None, scheme="https", connect=None):
        if scheme == "http" and self.fault != "plain http":
            return Answer(301, {"location": f"https://{host}{path}"}, "")
        headers = {**(headers or {}), **ADDED}
        if host != PUBLIC:
            if self.fault == "any name":                   # the tunnel answers any name as the public one
                host = PUBLIC
            elif self.fault == "names pass bare":          # it passes the name on, and the app's lock
                headers = {k: v for k, v in headers.items() if k not in ADDED}     # is gone too
            elif self.fault != "names pass":               # it passes the name on
                return Answer(403, {"cf-ray": "x"}, "error code: 1003")
        if path.startswith("/stream/") and ".." not in path:      # TestClient would never return
            return Answer(200, {"referrer-policy": "no-referrer", "x-frame-options": "DENY"}, "")
        r = self.app.request(method, f"http://{host}{path}", headers=headers, follow_redirects=False)
        out = {k.lower(): v for k, v in r.headers.items()} | {"cf-ray": "x", "cf-cache-status": "DYNAMIC"}
        if self.fault == "cached":
            out["cf-cache-status"] = "HIT"
        if self.fault == "age":
            out["age"] = "7"
        if self.fault == "no hsts":
            out.pop("strict-transport-security", None)
        if self.fault == "not cloudflare":
            out.pop("cf-ray")
        if self.fault == "a file" and path == "/.env":
            return Answer(200, out, "SECRET=1")
        if self.fault == "admin open" and path == "/api/admin/status":
            return Answer(401, out, '{"detail":"admin token required"}')
        if self.fault == "odd admin open" and path == "//api/admin/status":
            return Answer(200, out, "{}")
        return Answer(r.status_code, out, r.text)


class Local:
    """A Site for --local: straight to the app, as on the server."""
    public, local = PUBLIC, True

    def __init__(self, app, fault=None):
        self.app, self.fault = app, fault

    def ask(self, host, path, method="GET", headers=None, scheme="https", connect=None):
        if self.fault == "no lock":                        # as if the app ignored Cloudflare's headers
            headers = {k: v for k, v in (headers or {}).items() if not k.lower().startswith("cf-")}
        r = self.app.request(method, f"http://{host}{path}", headers=headers, follow_redirects=False)
        return Answer(r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.text)


@pytest.fixture
def service(tmp_path, clock):
    settings = Settings(nats_password="p" * 20, admin_token="t" * 40, cookie_key=bytes(range(32)),
                        db_path=tmp_path / "rush.db", cookie_secure=True, public_host=PUBLIC,
                        admin_host=ADMIN, durable="rush-service")
    app = create_app(settings, clock_us=clock, background=False)
    ready(app.state.game)
    with TestClient(app) as client:
        yield client


def failed(site, capsys):
    """The FAIL lines of all checks but the streams'."""
    report = Report()
    for check in (tool.check_https, tool.check_caching, tool.check_refusals,
                  tool.check_admin_on_public, tool.check_admin_elsewhere):
        check(site, report)
    lines = capsys.readouterr().out.splitlines()
    out = [line for line in lines if line.startswith("FAIL")]
    assert len(out) == report.failures and len(lines) > 10
    return out


@pytest.mark.parametrize("site", [Cloudflare, Local])
def test_a_protected_site_passes(service, capsys, site):
    assert failed(site(service), capsys) == []


@pytest.mark.parametrize("fault, texts", [
    ("plain http", ["plain http"]),
    ("no hsts", ["strict-transport-security"]),
    ("not cloudflare", ["through Cloudflare"]),
    ("cached", ["is not cached"] * 4),
    ("age", ["is not cached"] * 4),
    ("any name", ["names that are not ours"]),
    ("names pass", ["names that are not ours"]),           # the app's own lock still holds
    ("names pass bare", ["names that are not ours", "no admin route is reached", "no odd spelling"]),
    ("a file", ["paths that must not exist"]),
    ("admin open", ["admin routes are refused"]),
    ("odd admin open", ["odd spellings are refused"]),
])
def test_one_missing_protection_fails_its_check(service, capsys, fault, texts):
    lines = failed(Cloudflare(service, fault), capsys)
    assert len(lines) == len(texts) and all(text in line for text, line in zip(texts, lines)), lines


def test_local_mode_finds_an_app_that_ignores_cloudflares_headers(service, capsys):
    lines = failed(Local(service, "no lock"), capsys)
    assert len(lines) == 1 and "with a Cloudflare header" in lines[0], lines


def test_the_admin_routes_come_from_the_app(service):
    paths = {r.path for r in service.app.routes if r.path.startswith("/api/admin")}
    assert {path for _, path in tool.admin_routes()} == paths and len(paths) >= 6


# ---- streams ---------------------------------------------------------------------------------

class Streams:
    """A Site whose streams send a message every 20 ms, numbered like the hub's ids, and pings."""
    public, local = PUBLIC, False

    def __init__(self, fault=None):
        self.began, self.fault = time.time(), fault

    def stream_client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.answer), base_url="https://rush.test")

    async def answer(self, request):
        headers = {"content-type": "text/event-stream", "cf-cache-status": "DYNAMIC", "cache-control": "no-store"}
        if self.fault == "cached":
            headers["cf-cache-status"] = "HIT"
        if self.fault == "no-cache":                       # a cache may keep a copy and check it
            headers["cache-control"] = "no-cache"
        if self.fault == "compressed":
            headers["content-encoding"] = "identity"
        return httpx.Response(200, headers=headers, content=self.body(request))

    async def body(self, request):
        live, last = request.url.path == "/stream/live", request.headers.get("last-event-id")
        began = time.time()
        n = int((began - self.began) / 0.02)
        if last is None or self.fault == "snapshot":
            yield self.event(n, "snapshot", began)
        elif self.fault != "missed":
            n = int(last.split("-")[1])
        while True:
            if self.fault == "cut" and time.time() - began > 0.2:
                return
            if self.fault == "breaks" and time.time() - began > 0.2:
                raise httpx.ReadError("gone")
            if self.fault == "silent" and time.time() - began > 0.2:
                await asyncio.sleep(60)
            now = int((time.time() - self.began) / 0.02)
            while live and n < now:
                n += 1
                yield self.event(1 if self.fault == "repeated" else n, "event", self.began + 0.02 * n)
            yield b": ping\n\n"
            await asyncio.sleep(0.02)

    @staticmethod
    def event(n, kind, t):
        data = json.dumps({"type": kind, "server_time_us": round(t * 1_000_000)})
        return f"id: run-{n}\nevent: {kind}\ndata: {data}\n\n".encode()


def stream_lines(monkeypatch, capsys, fault, seconds=1.5):
    monkeypatch.setattr(tool, "SILENCE_S", 0.8)
    monkeypatch.setattr(tool, "BREAK_S", 0.8)
    report = Report()
    asyncio.run(tool.check_streams(Streams(fault), report, seconds))
    lines = capsys.readouterr().out.splitlines()
    assert len([line for line in lines if line.startswith("FAIL")]) == report.failures
    return [line for line in lines if line.startswith("FAIL")], lines


def test_good_streams_pass(monkeypatch, capsys):
    fails, lines = stream_lines(monkeypatch, capsys, None)
    assert fails == [] and sum(line.startswith("PASS") for line in lines) == 9, lines


@pytest.mark.parametrize("fault, text", [
    ("cut", "stayed open"), ("breaks", "stayed open"), ("silent", "longest silence"),
    ("cached", "not cached"), ("no-cache", "not cached"), ("compressed", "not compressed"), ("repeated", "each once"),
    ("snapshot", "without a snapshot"), ("missed", "messages of the break"),
])
def test_a_bad_stream_fails_its_check(monkeypatch, capsys, fault, text):
    fails, lines = stream_lines(monkeypatch, capsys, fault)
    assert fails and any(text in line for line in fails), lines
