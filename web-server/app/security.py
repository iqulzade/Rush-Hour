"""The secrecy filter, security headers, player sessions, PIN and nickname rules, rate
limits and the admin check. Security events are logged with the client's IP, never with
a secret."""

import base64
import hashlib
import hmac
import logging
import secrets
import time
import unicodedata
from collections import defaultdict, deque

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from starlette.datastructures import Headers

COOKIE = "rush_player"
NICKNAME_MAX = 16
HIDDEN = frozenset({"running", "guessing", "locked"})      # A, B, C are secret (rule 4)
SECRET_TYPES = frozenset({"results", "counts", "model"})
ADMIN_FAILURES_PER_MINUTE = 10
log = logging.getLogger("rush.security")


def public(message, state):
    """The one gate for everything players and the Live tab receive (root CLAUDE.md, rule 4).

    In Running, Guessing and Locked it drops game-job (A, B, C) events and any message
    carrying counts, model numbers or results, and takes the game starts out of a list of
    starts. Otherwise the message passes unchanged.
    """
    if state not in HIDDEN:
        return message
    if message.get("type") == "event" and message.get("kind") == "game":
        return None
    if message.get("type") in SECRET_TYPES:
        return None
    if message.get("type") == "starts":
        return {k: v for k, v in message.items() if k != "game"}
    return message


# ---- Security headers -----------------------------------------------------------------

COMMON_HEADERS = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                  (b"referrer-policy", b"no-referrer")]
DATA_HEADERS = [(b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'")]
NO_STORE = [(b"cache-control", b"no-store")]
HSTS = [(b"strict-transport-security", b"max-age=86400")]     # HTTPS only, for a day
# The pages: scripts, styles, fonts and images only from this app, no inline code, requests
# only back to it; forms never submit by themselves (the page sends them, so a PIN never ends
# up in an address). Wake Lock keeps a phone awake during a game; nothing else is allowed.
PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
PAGE_HEADERS = [(b"content-security-policy", PAGE_CSP.encode()),
                (b"permissions-policy", b"screen-wake-lock=(self), camera=(), microphone=(), "
                                        b"geolocation=(), payment=(), usb=()")]
NO_CACHE = [(b"cache-control", b"no-cache")]       # pages and files: asked again each time (ETag)


class SecurityHeaders:
    """Adds security headers to every HTTP response. Pure ASGI on purpose: it changes only
    the response start, so SSE bodies stream through untouched (Starlette's
    BaseHTTPMiddleware and slowapi's middleware both get in the way of streaming). JSON
    under /api/ and the streams under /stream/ are never stored by any cache: no-store, which
    Cloudflare obeys even where a cache rule makes the name cacheable. It replaces the streams'
    own no-cache, with which Cloudflare kept a copy on 28 Nov. The pages of step 5 set their
    own policy. Everything else (the pages and their files) gets the pages' policy and
    no-cache. With `hsts` (behind Cloudflare) browsers are told to use HTTPS only."""

    def __init__(self, app, hsts=False):
        self.app, self.hsts = app, hsts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        extra = COMMON_HEADERS + (HSTS if self.hsts else [])
        if path.startswith(("/api/", "/stream/")):
            extra += DATA_HEADERS + NO_STORE
        else:
            extra += PAGE_HEADERS + NO_CACHE

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                # Ours replaces any cache-control of the route: exactly one per response.
                own = [h for h in message.get("headers", []) if h[0].lower() != b"cache-control"]
                message = {**message, "headers": [*own, *extra]}
            await send(message)

        await self.app(scope, receive, send_with_headers)


ADMIN_PATH = "/api/admin"
ADMIN_PREFIXES = (ADMIN_PATH, "/admin")      # the admin API and the admin page


class AdminNameOnly:
    """Service mode: admin routes exist only on the admin name, 127.0.0.1, which only a program
    on this server sends (the app listens on 127.0.0.1 and the tunnel passes only the public
    name), and never for a request that came through Cloudflare: Cloudflare adds its cf-*
    headers to every request, and a visitor cannot remove them. Otherwise every method gets the
    404 of an unknown path. The same holds for the admin page under /admin. It goes by the
    decoded path, as the router does, so odd spellings of a URL cannot reach a route around
    it. Pure ASGI, so streams pass untouched."""

    def __init__(self, app, admin_host):
        self.app, self.admin_host = app, admin_host

    async def __call__(self, scope, receive, send):
        app = self.app
        if scope["type"] == "http" and scope["path"].startswith(ADMIN_PREFIXES):
            name = Headers(scope=scope).get("host", "").split(":")[0]
            via_cloudflare = any(key.lower().startswith(b"cf-") for key, _ in scope["headers"])
            if name != self.admin_host or via_cloudflare:
                app = JSONResponse({"detail": "Not Found"}, status_code=404)
        await app(scope, receive, send)


# ---- PIN and nicknames ----------------------------------------------------------------

# Every game's PIN (the user's decision, 30 Nov): it and its QR are printed in the slides, so it
# must never change. It keeps strangers out of a class's game while joining is open; it is not
# a secret, like the PIN on the projector before.
GAME_PIN = "169241"


def new_player_id():
    return secrets.token_urlsafe(16)


def clean_nickname(raw):
    """(nickname, key). Unicode NFKC first, so a fullwidth "Ａyla" becomes "Ayla", and runs
    of spaces collapse; then 1 to 16 letters (any script), digits, spaces and - _ .
    The key is casefolded, so nicknames are unique ignoring case."""
    nickname = " ".join(unicodedata.normalize("NFKC", str(raw)).split())
    if not 1 <= len(nickname) <= NICKNAME_MAX:
        raise ValueError(f"a nickname has 1 to {NICKNAME_MAX} characters")
    if not all(ch.isalnum() or ch in " -_." for ch in nickname):
        raise ValueError("a nickname may contain letters, digits, spaces and - _ .")
    return nickname, unicodedata.normalize("NFKC", nickname.casefold())


# ---- Player cookie: the player id plus an HMAC of it, so it cannot be forged ----------

def _mac(key, text):
    digest = hmac.new(key, text.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=")


def sign(player_id, key):
    return f"{player_id}.{_mac(key, player_id).decode()}"


def verify(cookie, key):
    """The player id from a signed cookie, or None."""
    player_id, _, mac = (cookie or "").rpartition(".")
    if player_id and hmac.compare_digest(mac.encode("utf-8", "replace"), _mac(key, player_id)):
        return player_id
    return None


def player_id(request: Request):
    return verify(request.cookies.get(COOKIE), request.app.state.settings.cookie_key)


# ---- Rate limits ------------------------------------------------------------------

def client_ip(request: Request):
    """The client's IP. Behind cloudflared (step 4b) every request comes from 127.0.0.1
    and Cloudflare names the real client in CF-Connecting-IP; nobody else may set it."""
    host = request.client.host if request.client else "unknown"
    if host in ("127.0.0.1", "::1"):
        return request.headers.get("cf-connecting-ip") or host
    return host


def player_or_ip(request: Request):
    pid = player_id(request)
    return f"player:{pid}" if pid else f"ip:{client_ip(request)}"


def make_limiter():
    """In-memory limits, applied by decorators on the JSON routes only. slowapi's ASGI
    middleware sends the response start again before every body chunk, which breaks the
    SSE streams. Note: slowapi reads a .env file from the working directory if there is
    one; the app runs from web-server/, which has none."""
    return Limiter(key_func=client_ip, headers_enabled=False)


class Throttle:
    """True at most once per key and `every_s`, so a flood cannot fill the log."""

    def __init__(self, every_s=60.0, clock=time.monotonic):
        self.every_s, self.clock, self.last = every_s, clock, {}

    def __call__(self, key):
        now = self.clock()
        if key in self.last and now - self.last[key] < self.every_s:
            return False
        if len(self.last) > 10_000:
            self.last.clear()
        self.last[key] = now
        return True


def rate_limited(request: Request, exc):
    """slowapi's 429 response, plus at most one log line per client and route a minute."""
    ip = client_ip(request)
    if request.app.state.rate_log((ip, request.url.path)):
        log.warning("rate limit hit by %s on %s (%s)", ip, request.url.path, exc.detail)
    return _rate_limit_exceeded_handler(request, exc)


# ---- Admin ------------------------------------------------------------------------

class AdminGuard:
    """Counts wrong admin tokens per client IP. After 10 in a minute, more wrong tokens
    from that IP get 429 until the minute has passed. The right token always works, so
    nobody on a shared school IP can lock the admin out."""

    def __init__(self, limit=ADMIN_FAILURES_PER_MINUTE, window_s=60.0, clock=time.monotonic):
        self.limit, self.window_s, self.clock = limit, window_s, clock
        self.failures = defaultdict(deque)

    def blocked(self, ip):
        times, now = self.failures[ip], self.clock()
        while times and now - times[0] > self.window_s:
            times.popleft()
        return len(times) >= self.limit

    def failed(self, ip):
        if len(self.failures) > 10_000:
            self.failures.clear()
        self.failures[ip].append(self.clock())


def require_admin(request: Request):
    """Admin routes need `Authorization: Bearer <token>`, compared in constant time."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    expected = request.app.state.settings.admin_token.encode()
    if scheme.lower() == "bearer" and hmac.compare_digest(token.encode("utf-8", "replace"), expected):
        return
    guard, ip = request.app.state.admin_guard, client_ip(request)
    if guard.blocked(ip):
        raise HTTPException(429, "too many wrong admin tokens from this address; wait a minute")
    guard.failed(ip)
    log.warning("wrong admin token from %s on %s", ip, request.url.path)
    raise HTTPException(401, "admin token required")
