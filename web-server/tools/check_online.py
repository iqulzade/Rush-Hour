"""Check the running site through the internet, as a phone outside sees it (PASS/FAIL lines).

    web-server\\.venv\\Scripts\\python web-server\\tools\\check_online.py [--seconds 150]
    web-server\\.venv\\Scripts\\python web-server\\tools\\check_online.py --local [--seconds 40]
    web-server\\.venv\\Scripts\\python web-server\\tools\\check_online.py --rate-rule

Needs the services rush-app and rush-tunnel running, and no game running. It reads no secret,
logs in nowhere and changes nothing. --local skips Cloudflare and asks the service on
127.0.0.1:8000 (to try this tool, or the service right after a deploy; HTTPS and caching are
not checked then).

  1. HTTPS with a valid certificate, HSTS, no-store; plain http is not answered
  2. nothing is cached by Cloudflare: the API, the page, its files
  3. the page and every file under /static/ arrive as deploy\\web.ps1 ships them (the git
     archive of HEAD): the same bytes, each with its type and the page's policy. So no file is
     missing or stale, and Cloudflare changes nothing on the way
  4. paths that must not exist and names that are not ours are refused
  5. every admin route (taken from the app), the admin page's files and odd spellings of them:
     refused on the public name
  6. no other name reaches an admin route or the admin page through Cloudflare either: they
     exist only for 127.0.0.1 on the server itself. With --local: there they ask for the token
     (the page is there), and they refuse a request that carries a header of Cloudflare's
  7. both streams stay open --seconds (Cloudflare cuts a response that is silent for 125 s),
     with their pings; the live stream resumes after a break with its last id

--rate-rule checks only Cloudflare's rate rule, once after its paths changed: 600 quick
requests to /api/schedule and /api/starts pass its 400 per 10 s only if it counts both. This
server's address is then blocked on the rule's paths for 10 s.
Exit code 0 means every check passed.
"""

import argparse
import asyncio
import http.client
import io
import json
import mimetypes
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter, namedtuple
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

import httpx

WEB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WEB), str(WEB / "tools")]
from public_dns import use_public_dns                              # noqa: E402

TLS = ssl.create_default_context()
REFUSED = (400, 403, 404, 405, 421)     # never 200 (answered), 401 or 429 (an admin route was reached)
UNCACHED = (None, "DYNAMIC", "BYPASS")       # cf-cache-status of a response Cloudflare did not cache
PING_S, SILENCE_S = 15, 25                   # FastAPI pings an idle stream every 15 s
BREAK_S = 8                                  # several A and B starts happen meanwhile

# Other spellings of /api/admin/status. The app goes by the decoded path (tests/test_service.py).
TRICKS = ("/%61pi/admin/status", "/api/%61dmin/status", "/api/admin%2Fstatus", "//api/admin/status",
          "/api//admin/status", "/api/./admin/status", "/api/x/../admin/status", "/api/admin/status/",
          "/API/ADMIN/STATUS", "/api/admin;x=1/status", "/api/admin/status;x", "/api\\admin\\status",
          "/api/admin", "/api/admin/", "/stream/../api/admin/status")
# ... and of the admin page (tests/test_pages.py tries them on the app itself).
ADMIN_TRICKS = ("/%61dmin/", "/admin%2Findex.html", "/ADMIN/", "//admin/", "/admin/./index.html",
                "/admin;x=1/", "/static/../admin/index.html", "/static/%2e%2e/admin/admin.js")
NOT_THERE = ("/docs","/redoc", "/openapi.json", "/.env", "/.git/config", "/secrets/dev.env",
             "/data/rush.db", "/app/config.py", "/api/nothing", "/metrics", "/ready")
NOT_OURS = ("x.{public}", "rush.example.com", "127.0.0.1", "10.13.2.3", "localhost")
ADMIN_NAME = "127.0.0.1"         # the only name with admin routes (RUSH_ADMIN_HOST in deploy/web.ps1)
ELSEWHERE = ("127.0.0.1", "127.0.0.1:8000", "localhost", "10.13.2.3", "rush-admin.baysarb.com")
CLOUDFLARE = {"CF-Connecting-IP": "203.0.113.9", "CF-Ray": "8e2c0b7a9f1d4c3b-AMS"}   # it adds both
CACHE_PATHS = ("/api/state", "/api/health", "/api/schedule", "/api/starts", "/api/state?x=1.css",
               "/api/nothing", "/", "/static/js/app.js", "/static/fonts/caladea-400-latin.woff2")
RATE_PATHS = ("/api/schedule", "/api/starts")     # in the rate rule since build step 5.6 (docs/setup.md 4)
RATE_EACH, RATE_AT_ONCE = 300, 20                 # 600 requests pass the rule's 400 only if both count
BLOCK_S = 10                                      # how long the rule then blocks an address

Answer = namedtuple("Answer", "status headers body")       # headers: lower-case name -> value


def header_map(pairs):
    """Lower-case name -> value; a header that came twice is joined with ", ", as HTTP reads it."""
    out = {}
    for name, value in pairs:
        name = name.lower()
        out[name] = f"{out[name]}, {value}" if name in out else value
    return out


class Report:
    def __init__(self):
        self.failures = 0

    def check(self, ok, text):
        print(("PASS  " if ok else "FAIL  ") + text)
        if not ok:
            self.failures += 1

    @staticmethod
    def info(text):
        print("      " + text)


class Site:
    """Where the requests go: to Cloudflare, or with --local straight to the service."""

    def __init__(self, args):
        self.public, self.local = args.public_host, args.local

    def ask(self, host, path, method="GET", headers=None, scheme="https", connect=None):
        """One request with the path exactly as given; redirects are not followed."""
        if self.local:
            connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=20)
        elif scheme == "https":
            connection = http.client.HTTPSConnection(connect or host, timeout=20, context=TLS)
        else:
            connection = http.client.HTTPConnection(connect or host, timeout=20)
        try:
            connection.request(method, path, headers={"Host": host, **(headers or {})})
            r = connection.getresponse()
            return Answer(r.status, header_map(r.getheaders()), r.read(4096).decode("utf-8", "replace"))
        finally:
            connection.close()

    def fetch(self, path):
        """GET a file on the public name, the whole body as bytes (no compression is asked for)."""
        if self.local:
            connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=30)
        else:
            connection = http.client.HTTPSConnection(self.public, timeout=30, context=TLS)
        try:
            connection.request("GET", path, headers={"Host": self.public})
            r = connection.getresponse()
            return Answer(r.status, header_map(r.getheaders()), r.read())
        finally:
            connection.close()

    def stream_client(self):
        url = "http://127.0.0.1:8000" if self.local else f"https://{self.public}"
        return httpx.AsyncClient(base_url=url, headers={"Host": self.public}, verify=TLS,
                                 timeout=httpx.Timeout(20, read=60))


def admin_routes():
    """(method, path) of every admin route, taken from the app itself (made-up settings)."""
    from app.config import Settings
    from app.main import create_app
    with tempfile.TemporaryDirectory() as folder:
        app = create_app(Settings(nats_password="-", admin_token="-", cookie_key=b"-",
                                  db_path=Path(folder) / "x.db"), background=False)
        found = sorted((method, r.path) for r in app.routes if r.path.startswith("/api/admin")
                       for method in r.methods)
        app.state.db.close()
    return found


def admin_page():
    """The admin page's paths: /admin, /admin/ and every file of web-server/admin."""
    from app.main import ADMIN
    return ["/admin", "/admin/"] + ["/admin/" + f.relative_to(ADMIN).as_posix()
                                    for f in sorted(ADMIN.rglob("*")) if f.is_file()]


def page_files():
    """(URL path, bytes) of the public page and its files as deploy\\web.ps1 ships HEAD: from
    `git archive`, with the line ends git gives them here (CRLF, by core.autocrlf), not from the
    working tree. "/" is index.html."""
    tar = subprocess.run(["git", "-C", str(WEB.parent), "archive", "--format=tar", "HEAD", "web-server/static"],
                         capture_output=True, check=True).stdout
    files = {}
    with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
        for member in archive.getmembers():
            if member.isfile():
                files["/static/" + member.name.removeprefix("web-server/static/")] = archive.extractfile(member).read()
    return [("/", files["/static/index.html"])] + sorted(files.items())


def page_policy():
    """The headers of every page and file, as security.SecurityHeaders sends them in service mode."""
    from app.security import COMMON_HEADERS, HSTS, NO_CACHE, PAGE_HEADERS
    return {k.decode(): v.decode() for k, v in COMMON_HEADERS + HSTS + PAGE_HEADERS + NO_CACHE}


def is_refused(answer):
    return answer.status in REFUSED


def from_app(answer):
    """Did the app answer? Both headers are on every answer of its own (security.SecurityHeaders)."""
    return answer.headers.get("referrer-policy") == "no-referrer" and answer.headers.get("x-frame-options") == "DENY"


def reaches_admin(answer):
    """The app answered with anything but its refusals of a name (400) or a route (404)."""
    return from_app(answer) and answer.status not in (400, 404)


def ask_following(site, host, path, method="GET", headers=None, connect=None):
    """Ask; if sent on to a plain spelling under the same name, ask that, as a browser would."""
    a = site.ask(host, path, method, headers, connect=connect)
    if a.status in (301, 307, 308):
        to = urlsplit(a.headers.get("location", ""))
        if to.hostname in (None, host.split(":")[0]):
            a = site.ask(host, to.path, method, headers, connect=connect)
    return a


def is_uncached(answer):
    return answer.headers.get("cf-cache-status") in UNCACHED and "age" not in answer.headers


# ---- the checks ----------------------------------------------------------------------------

def check_https(site, report):
    a = site.ask(site.public, "/api/state")
    ok = a.status == 200 and json.loads(a.body or "{}").get("type") == "state"
    report.check(ok, f"https://{site.public}/api/state answers (code {a.status})")
    for header, want in (("strict-transport-security", "max-age=86400"), ("cache-control", "no-store"),
                         ("x-content-type-options", "nosniff"), ("x-frame-options", "DENY")):
        report.check(a.headers.get(header) == want, f"{header}: {a.headers.get(header)}")
    if site.local:
        return
    report.check("cf-ray" in a.headers, "it comes through Cloudflare")
    plain = site.ask(site.public, "/api/state", scheme="http")
    to_https = plain.status in (301, 308) and plain.headers.get("location", "").startswith(f"https://{site.public}/")
    report.check(to_https, f"plain http is sent on to https (code {plain.status})")


def check_caching(site, report):
    if site.local:
        return
    for path in CACHE_PATHS:
        answers = [site.ask(site.public, path) for _ in range(2)]
        report.check(all(map(is_uncached, answers)),
                     f"{path} is not cached (cf-cache-status {answers[-1].headers.get('cf-cache-status')})")


def kind_of(answer):
    return answer.headers.get("content-type", "").split(";")[0].strip()


def check_pages(site, report):
    import app.main  # noqa: F401           the app's own file types for mimetypes, whatever Windows says
    files = page_files()
    answers = [(path, body, site.fetch(path)) for path, body in files]
    _, body, a = answers[0]
    report.check(a.status == 200 and a.body == body and kind_of(a) == "text/html",
                 f"/ is index.html as committed ({len(a.body):,} of {len(body):,} bytes, "
                 f"{kind_of(a) or 'no type'}, code {a.status})")
    policy = page_policy()
    bad = [(path, name) for path, _, a in answers for name, value in policy.items() if a.headers.get(name) != value]
    report.check(not bad, f"/ and the {len(files) - 1} files under /static/ carry the page's policy "
                          f"(CSP, Permissions-Policy, no-cache, nosniff, DENY, no-referrer, HSTS) {bad[:5] or ''}".rstrip())
    bad = []
    for path, body, a in answers[1:]:
        if a.status != 200:
            bad.append((path, a.status))
        elif a.body != body:
            bad.append((path, "not the committed bytes"))
        elif kind_of(a) != mimetypes.guess_type(path)[0]:
            bad.append((path, kind_of(a)))
    report.check(not bad, f"the {len(files) - 1} files under /static/ arrive as committed, "
                          f"each with its type {bad[:5] or ''}".rstrip())


def check_refusals(site, report):
    bad = [(p, a.status) for p in NOT_THERE for a in [site.ask(site.public, p)] if not is_refused(a)]
    report.check(not bad, f"{len(NOT_THERE)} paths that must not exist are refused {bad or ''}".rstrip())
    # With --local the admin name is one of ours: the service answers it (check_admin_elsewhere).
    names = [n.format(public=site.public) for n in NOT_OURS if not (site.local and n == ADMIN_NAME)]
    bad = [(n, a.status) for n in names for a in [site.ask(n, "/api/state", connect=site.public)]
           if a.status == 200 or '"state"' in a.body]
    report.check(not bad, f"{len(names)} names that are not ours are refused {bad or ''}".rstrip())


def check_admin_on_public(site, report):
    routes, page = admin_routes(), admin_page()
    bad = [(m, p, a.status) for m, p in routes for a in [site.ask(site.public, p, m)] if not is_refused(a)]
    bad += [(p, a.status) for p in page for a in [site.ask(site.public, p)] if not is_refused(a)]
    report.check(len(routes) >= 6 and len(page) >= 4 and not bad,
                 f"{len(routes)} admin routes are refused on {site.public}, and the admin page's "
                 f"{len(page)} paths {bad or ''}".rstrip())
    tricks = TRICKS + ADMIN_TRICKS
    bad = [(p, a.status) for p in tricks for a in [ask_following(site, site.public, p)] if not is_refused(a)]
    report.check(not bad, f"{len(tricks)} odd spellings are refused on {site.public} {bad or ''}".rstrip())


def check_admin_elsewhere(site, report):
    routes, page = admin_routes(), admin_page()
    asks = routes + [("GET", p) for p in page]
    if site.local:
        a, b = site.ask(ADMIN_NAME, "/api/admin/status"), site.ask(ADMIN_NAME, "/admin/")
        report.check(a.status == 401 and b.status == 200,
                     f"admin routes on {ADMIN_NAME} ask for the token (code {a.status}), "
                     f"and the admin page is there (code {b.status})")
        bad = [(m, p, h, a.status) for m, p in asks for h in CLOUDFLARE
               for a in [site.ask(ADMIN_NAME, p, m, {h: CLOUDFLARE[h]})] if a.status != 404]
        report.check(not bad, f"{len(routes)} admin routes and the admin page on {ADMIN_NAME} are refused "
                              f"with a Cloudflare header {bad or ''}".rstrip())
        return
    bad = [(n, m, p, a.status) for n in ELSEWHERE for m, p in asks
           for a in [site.ask(n, p, m, connect=site.public)] if reaches_admin(a)]
    report.check(not bad, f"no admin route is reached through Cloudflare as {', '.join(ELSEWHERE)}, "
                          f"nor the admin page {bad or ''}".rstrip())
    tricks = TRICKS + ADMIN_TRICKS
    bad = [(n, p, a.status) for n in ELSEWHERE for p in tricks
           for a in [ask_following(site, n, p, connect=site.public)] if reaches_admin(a)]
    report.check(not bad, f"no odd spelling reaches one either ({len(tricks)} per name) {bad or ''}".rstrip())


class Stream:
    """One SSE connection: its events (id, event, data), pings, silences and delays."""

    def __init__(self):
        self.events, self.pings, self.delays_ms, self.headers = [], 0, [], {}
        self.status, self.longest, self.open_s, self.error = 0, 0.0, 0.0, ""

    async def read(self, client, path, seconds, last_id=None, stop=lambda s: False):
        """Read until `seconds` are over, stop(self) says so, or the server ends the stream."""
        began = last = time.monotonic()
        headers = {"Last-Event-ID": last_id} if last_id else {}
        fields = {}
        try:
            async with asyncio.timeout(seconds):
                async with client.stream("GET", path, headers=headers) as r:
                    self.headers, self.status = {k.lower(): v for k, v in r.headers.items()}, r.status_code
                    async for line in r.aiter_lines():
                        now = time.monotonic()
                        self.longest, last = max(self.longest, now - last), now
                        if line.startswith(":"):
                            self.pings += 1
                        elif line:
                            name, _, value = line.partition(":")
                            fields[name] = value.removeprefix(" ")
                        elif fields:
                            data = json.loads(fields.get("data", "{}"))
                            self.delays_ms.append(time.time() * 1000 - data.get("server_time_us", 0) / 1000)
                            self.events.append((fields.get("id"), fields.get("event"), data))
                            fields = {}
                            if stop(self):
                                break
        except TimeoutError:
            pass
        except httpx.HTTPError as err:                     # the connection broke
            self.error = f" ({type(err).__name__})"
        end = time.monotonic()
        self.open_s, self.longest = end - began, max(self.longest, end - last)
        return self


def numbers(events):
    return [int(i.rpartition("-")[2]) for i, _, _ in events if i]


async def check_streams(site, report, seconds):
    live, game = Stream(), Stream()
    report.info(f"both streams stay open for {seconds} s ...")
    async with site.stream_client() as client:
        await asyncio.gather(live.read(client, "/stream/live", seconds), game.read(client, "/stream/game", seconds))
        for name, s in (("live", live), ("game", game)):
            report.check(s.open_s >= seconds - 1, f"/stream/{name} stayed open {s.open_s:.0f} s ({len(s.events)} messages, {s.pings} pings){s.error}")
            report.check(s.longest < SILENCE_S, f"/stream/{name}: longest silence {s.longest:.1f} s (a ping is due every {PING_S} s)")
            answer = Answer(s.status, s.headers, "")
            report.check(s.headers.get("content-type", "").startswith("text/event-stream") and is_uncached(answer)
                         and s.headers.get("cache-control") == "no-store" and "content-encoding" not in s.headers,
                         f"/stream/{name}: an event stream, not cached (no-store), not compressed")
        ids = numbers(live.events)
        report.check(len(ids) > 3 and ids == sorted(set(ids)), f"/stream/live: {len(ids)} ids, each once, in order")
        new = live.delays_ms[1:]
        if new:
            report.info(f"delay from the server to here: median {median(new):.0f} ms, at most {max(new):.0f} ms")

        if not ids:
            return
        last_id = live.events[-1][0]
        await asyncio.sleep(BREAK_S)
        again = await Stream().read(client, "/stream/live", 20, last_id, stop=lambda s: len(s.events) >= 5)
        got = numbers(again.events)
        report.check(bool(got) and again.events[0][1] != "snapshot" and got == sorted(set(got))
                     and got[0] > numbers(live.events)[-1],
                     f"after a break the live stream resumes behind id {last_id} (first {got[0] if got else None}), without a snapshot")
        report.check(bool(again.delays_ms) and again.delays_ms[0] > 250 * BREAK_S,
                     f"the messages of the break came too (the first is older than {BREAK_S / 4:g} s)")


async def check_rate_rule(site, report):
    """Cloudflare's rate rule counts both paths: 600 HEAD requests pass its 400 only if both count.
    HEAD costs the app nothing (it answers 405 at once); Cloudflare counts every request to a path
    of the rule, whatever the method or the answer."""
    order = [RATE_PATHS[i % 2] for i in range(2 * RATE_EACH)]
    report.info(f"{len(order)} requests to {' and '.join(RATE_PATHS)}, {RATE_AT_ONCE} at a time; "
                f"Cloudflare then blocks this address for {BLOCK_S} s")
    codes, todo, began = [], iter(order), time.monotonic()
    async with site.stream_client() as client:
        async def send():
            for path in todo:                     # shared: each request is sent once, by one of them
                try:
                    r = await client.head(path)
                    codes.append((r.status_code, from_app(Answer(r.status_code, header_map(r.headers.items()), ""))))
                except httpx.HTTPError:
                    codes.append((0, False))
        await asyncio.gather(*(send() for _ in range(RATE_AT_ONCE)))
    report.info(f"answers in {time.monotonic() - began:.1f} s (the rule counts 10 s): "
                + ", ".join(f"{n} x {code}{'' if own else ' (not the app)'}"
                            for (code, own), n in sorted(Counter(codes).items())))
    first = next((i for i, (code, own) in enumerate(codes) if code == 429 and not own), None)
    report.check(first is not None, f"Cloudflare's rate rule counts {' and '.join(RATE_PATHS)}: "
                 + (f"it refused from about request {first + 1} of {len(codes)} on (429)" if first is not None
                    else f"it refused none of {len(codes)} requests"))
    await asyncio.sleep(BLOCK_S + 1)
    a = site.ask(site.public, "/api/state")
    report.check(a.status == 200, f"the block ended after {BLOCK_S} s: /api/state answers again (code {a.status})")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--public-host", default="rush.baysarb.com")
    parser.add_argument("--seconds", type=int, default=150)
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--rate-rule", action="store_true",
                        help="only prove that Cloudflare's rate rule counts /api/schedule and /api/starts")
    args = parser.parse_args()
    if args.rate_rule and args.local:
        parser.error("--rate-rule tries Cloudflare's rule: not with --local")
    site, report = Site(args), Report()
    if not args.local:
        for name, address in use_public_dns(args.public_host).items():
            report.info(f"{name} is {address} in public DNS")
    state = json.loads(site.ask(site.public, "/api/state").body or "{}").get("state")
    if state not in ("lobby", "revealed", "discarded"):
        sys.exit(f"the game is {state}: these checks run only while no game runs "
                 f"(the streams need A, B and C; the rate rule would block this address)")
    if args.rate_rule:
        asyncio.run(check_rate_rule(site, report))
    else:
        for check in (check_https, check_caching, check_pages, check_refusals, check_admin_on_public,
                      check_admin_elsewhere):
            check(site, report)
        asyncio.run(check_streams(site, report, args.seconds))
    print("All checks passed." if not report.failures else f"{report.failures} check(s) FAILED.")
    return 1 if report.failures else 0


if __name__ == "__main__":
    sys.exit(main())
