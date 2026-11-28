"""tools/check_online.py finds what it looks for: the real app in service mode behind a simulated
Cloudflare passes, and taking one protection away makes exactly the right check fail."""

import asyncio
import json
import subprocess
import sys
import time
from collections import Counter

import check_online as tool
import httpx
import pytest
from check_online import Answer, Report
from conftest import ready
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import STATIC, create_app

PUBLIC, ADMIN = "rush.test", tool.ADMIN_NAME
ADDED = {"CF-Connecting-IP": "203.0.113.9", "CF-Ray": "8e2c0b7a9f1d4c3b-AMS"}    # by Cloudflare, always
GIT_FILES = tool.page_files      # the real one; the other tests get the working tree's (tree_files)
BEACON = b'<script defer src="https://static.cloudflareinsights.com/beacon.min.js"></script>'


@pytest.fixture(autouse=True)
def tree_files(monkeypatch):
    """The test app serves the working tree, whose text files git's archive gives other line ends."""
    def files():
        found = [("/static/" + f.relative_to(STATIC).as_posix(), f.read_bytes())
                 for f in sorted(STATIC.rglob("*")) if f.is_file()]
        return [("/", (STATIC / "index.html").read_bytes())] + found
    monkeypatch.setattr(tool, "page_files", files)


class Cloudflare:
    """A Site whose requests pass a simulated Cloudflare and tunnel in front of the real app.
    Only the public name is routed to the tunnel: Cloudflare refuses every other name."""
    public, local = PUBLIC, False

    def __init__(self, app, fault=None):
        self.app, self.fault = app, fault

    def ask(self, host, path, method="GET", headers=None, scheme="https", connect=None):
        a = self.send(host, path, method, headers, scheme)
        return a._replace(body=a.body.decode("utf-8", "replace"))

    def fetch(self, path):
        return self.send(PUBLIC, path, "GET", None, "https")

    def send(self, host, path, method, headers, scheme):
        if scheme == "http" and self.fault != "plain http":
            return Answer(301, {"location": f"https://{host}{path}"}, b"")
        headers = {**(headers or {}), **ADDED}
        if host != PUBLIC:
            if self.fault == "any name":                   # the tunnel answers any name as the public one
                host = PUBLIC
            elif self.fault == "names pass bare":          # it passes the name on, and the app's lock
                headers = {k: v for k, v in headers.items() if k not in ADDED}     # is gone too
            elif self.fault != "names pass":               # it passes the name on
                return Answer(403, {"cf-ray": "x"}, b"error code: 1003")
        if path.startswith("/stream/") and ".." not in path:      # TestClient would never return
            return Answer(200, {"referrer-policy": "no-referrer", "x-frame-options": "DENY"}, b"")
        if self.fault == "drops a file" and path == "/static/js/wake.js":
            path = "/static/js/gone.js"
        r = self.app.request(method, f"http://{host}{path}", headers=headers, follow_redirects=False)
        out = {k.lower(): v for k, v in r.headers.items()} | {"cf-ray": "x", "cf-cache-status": "DYNAMIC"}
        body = r.content
        if self.fault == "cached" or (self.fault == "caches files" and path.startswith("/static/")):
            out["cf-cache-status"] = "HIT"
        if self.fault == "age":
            out["age"] = "7"
        if self.fault == "no hsts":
            out.pop("strict-transport-security", None)
        if self.fault == "not cloudflare":
            out.pop("cf-ray")
        if self.fault == "files without csp" and path.startswith("/static/"):
            out.pop("content-security-policy", None)
        if self.fault == "wrong type" and path.endswith(".js"):
            out["content-type"] = "text/plain; charset=utf-8"
        if self.fault == "rewrites the page" and path == "/":        # as Cloudflare's Web Analytics would
            body = body.replace(b"</head>", BEACON + b"</head>")
        if self.fault == "a file" and path == "/.env":
            return Answer(200, out, b"SECRET=1")
        if self.fault == "admin open" and path == "/api/admin/status":
            return Answer(401, out, b'{"detail":"admin token required"}')
        if self.fault == "odd admin open" and path == "//api/admin/status":
            return Answer(200, out, b"{}")
        if self.fault == "admin page open" and path == "/admin/":
            return Answer(200, out, b"<!doctype html><title>Rush Hour: admin</title>")
        return Answer(r.status_code, out, body)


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

    def fetch(self, path):
        r = self.app.get(f"http://{PUBLIC}{path}")
        return Answer(r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content)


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
    for check in (tool.check_https, tool.check_caching, tool.check_pages, tool.check_refusals,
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
    ("no hsts", ["strict-transport-security", "carry the page's policy"]),
    ("not cloudflare", ["through Cloudflare"]),
    ("cached", ["is not cached"] * len(tool.CACHE_PATHS)),
    ("age", ["is not cached"] * len(tool.CACHE_PATHS)),
    ("caches files", ["is not cached"] * 2),
    ("rewrites the page", ["/ is index.html as committed"]),
    ("drops a file", ["arrive as committed"]),
    ("wrong type", ["arrive as committed"]),
    ("files without csp", ["carry the page's policy"]),
    ("any name", ["names that are not ours"]),
    ("names pass", ["names that are not ours"]),           # the app's own lock still holds
    ("names pass bare", ["names that are not ours", "no admin route is reached", "no odd spelling"]),
    ("a file", ["paths that must not exist"]),
    ("admin open", ["admin routes are refused"]),
    ("admin page open", ["admin routes are refused"]),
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


def test_the_admin_page_comes_from_its_folder():
    page = tool.admin_page()
    assert page[:2] == ["/admin", "/admin/"]
    assert {"/admin/index.html", "/admin/admin.js", "/admin/admin-view.js", "/admin/admin.css"} <= set(page)


def test_the_page_files_are_what_web_ps1_ships():
    """page_files() reads git's archive of HEAD, as deploy/web.ps1 does: every file of
    web-server/static in HEAD, the fonts byte for byte, and / is index.html."""
    files = dict(GIT_FILES())
    in_head = subprocess.run(["git", "ls-tree", "-r", "--name-only", "HEAD", "web-server/static"],
                             cwd=STATIC.parents[1], capture_output=True, text=True, check=True).stdout.split()
    assert list(files) == ["/"] + sorted("/static/" + p.removeprefix("web-server/static/") for p in in_head)
    font = "fonts/caladea-400-latin.woff2"
    assert files["/static/" + font] == (STATIC / font).read_bytes()          # -text: never changed
    assert files["/"] == files["/static/index.html"] and b"<!doctype html>" in files["/"].lower()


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


# ---- the rate rule ---------------------------------------------------------------------------

class RateRule:
    """A Site whose simulated Cloudflare counts the requests to the rule's `counted` paths and
    refuses those once it has counted 400 (the rule: 400 requests per 10 s from one address)."""
    public, local = PUBLIC, False

    def __init__(self, counted):
        self.counted, self.seen, self.sent, self.asked = counted, 0, Counter(), []

    def stream_client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.answer), base_url="https://rush.test")

    def answer(self, request):
        self.sent[(request.method, request.url.path)] += 1
        if request.url.path in self.counted:
            self.seen += 1
            if self.seen > 400:
                return httpx.Response(429, headers={"cf-ray": "x"}, text="error code: 1015")
        return httpx.Response(405, headers={"referrer-policy": "no-referrer", "x-frame-options": "DENY"})

    def ask(self, host, path, method="GET", headers=None, scheme="https", connect=None):
        self.asked.append(path)
        return Answer(200, {}, '{"type": "state"}')


@pytest.mark.parametrize("counted, failures", [
    (tool.RATE_PATHS, 0),                     # both counted: refused from the 401st request on
    (tool.RATE_PATHS[:1], 1),                 # a path missing from the rule: 300 counted, never refused
    ((), 1),
])
def test_the_rate_rule_check_needs_both_paths_counted(monkeypatch, capsys, counted, failures):
    monkeypatch.setattr(tool, "BLOCK_S", 0)
    site, report = RateRule(counted), Report()
    asyncio.run(tool.check_rate_rule(site, report))
    out = capsys.readouterr().out
    assert report.failures == failures, out
    assert site.sent == {("HEAD", path): tool.RATE_EACH for path in tool.RATE_PATHS}, site.sent
    assert site.asked == ["/api/state"]                               # then: is the block over?


def test_the_rate_rule_is_tried_through_cloudflare_only(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["check_online.py", "--rate-rule", "--local"])
    monkeypatch.setattr(tool, "use_public_dns", lambda *names: pytest.fail("names were looked up"))
    with pytest.raises(SystemExit):
        tool.main()
