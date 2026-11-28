"""The FastAPI app: routes, and the lifespan that runs ingest, the clock and the deadline.

One worker, so one process is the authority for the game (`app/serve.py` runs it, for the
service and for local runs). Every public response and stream message passes the secrecy
filter (security.public).
"""

import asyncio
import contextlib
import logging
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, ConfigDict, Field
from slowapi.errors import RateLimitExceeded
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from . import clock, config, qr, schedule, security, streams
from .db import DB
from .engine import Game, GameError
from .ingest import Ingest

log = logging.getLogger("rush")
COOKIE_AGE_S = 6 * 3600
MAX_BODY = 4096          # a join or an answer is under 200 bytes; nothing bigger is read
WEB = Path(__file__).resolve().parents[1]
STATIC = WEB / "static"  # the public page and its files
ADMIN = WEB / "admin"    # the admin page: served only on the admin name (security.AdminNameOnly)

# Windows may map .js to text/plain in its registry, and browsers refuse a module script of
# that type; these are the types the pages need, whatever the registry says.
for _type, _ext in (("text/javascript", ".js"), ("text/css", ".css"), ("text/html", ".html"),
                    ("image/svg+xml", ".svg"), ("font/woff2", ".woff2"), ("text/plain", ".txt")):
    mimetypes.add_type(_type, _ext)


class JoinBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pin: Annotated[str, Field(pattern=r"^\d{6}$")]
    nickname: Annotated[str, Field(max_length=64)]


class AnswerBody(BaseModel):
    """Strict: true/false, 5.0 and "5" are refused; only whole numbers pass."""
    model_config = ConfigDict(extra="forbid", strict=True)
    question: Annotated[int, Field(ge=1, le=2)]
    value: Annotated[int, Field(ge=0, le=9999)]


def create_app(settings=None, *, clock_us=None, background=True, guess_us=None):
    """The app. Tests pass their own settings and clock and no background tasks."""
    settings = settings or config.from_env()
    db = DB(settings.db_path)
    hub = streams.Hub()
    extra = {"clock": clock_us} if clock_us else {}
    game = Game(db, hub, settings, **extra, **({"guess_us": guess_us} if guess_us else {}))
    ingest = Ingest(settings, db, hub, game, **extra)
    limiter = security.make_limiter()

    @asynccontextmanager
    async def lifespan(app):
        game.startup()
        tasks = []
        if background:
            tasks = [asyncio.create_task(ingest.run(), name="ingest"),
                     asyncio.create_task(clock.watch(game, settings.ntp_host), name="clock")]
        log.info("app up: game %s is %s", game.game_id, game.state)
        try:
            yield
        finally:
            game.close()
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  max_body_size=MAX_BODY)
    if settings.admin_host:                 # service mode: two names, admin routes on one of them
        app.add_middleware(security.AdminNameOnly, admin_host=settings.admin_host)
        app.add_middleware(TrustedHostMiddleware, www_redirect=False,
                           allowed_hosts=[settings.public_host, settings.admin_host])
    app.add_middleware(security.SecurityHeaders, hsts=settings.cookie_secure)     # outermost
    app.state.settings, app.state.db, app.state.hub = settings, db, hub
    app.state.game, app.state.ingest, app.state.limiter = game, ingest, limiter
    app.state.admin_guard, app.state.rate_log = security.AdminGuard(), security.Throttle()
    app.add_exception_handler(RateLimitExceeded, security.rate_limited)

    @app.exception_handler(GameError)
    async def refused(request: Request, err: GameError):
        if err.status in (401, 403):       # a wrong PIN, a missing or forged player cookie
            log.info("refused %s %s from %s: %s", request.method, request.url.path,
                     security.client_ip(request), err.reason)
        return JSONResponse({"error": err.reason, "server_time_us": game.now_us()}, status_code=err.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, err: RequestValidationError):
        """Names each field and its problem, but never echoes the input back."""
        fields = [{"field": ".".join(str(p) for p in e.get("loc", ())[1:]) or "body",
                   "problem": e.get("msg", "invalid")} for e in err.errors()]
        return JSONResponse({"error": "invalid request", "fields": fields,
                             "server_time_us": game.now_us()}, status_code=422)

    def shown(message):
        """A REST payload after the secrecy filter, with server time."""
        out = security.public(message, game.state)
        if out is None:
            raise GameError(403, "hidden during the game")
        return {**out, "server_time_us": game.now_us()}

    # ---- public ----

    # Per-IP limits are generous because a whole class may share one IP; what a single
    # player can do is limited per player (the signed cookie).

    @app.get("/api/state")
    @limiter.limit("1200/minute")
    async def get_state(request: Request):
        return shown(game.public_state())

    @app.post("/api/join")
    @limiter.limit("120/minute")
    async def join(request: Request, body: JoinBody, response: Response):
        pid, nickname = game.join(body.pin, body.nickname)
        response.set_cookie(security.COOKIE, security.sign(pid, settings.cookie_key), max_age=COOKIE_AGE_S,
                            path="/", httponly=True, samesite="lax", secure=settings.cookie_secure)
        return shown({"type": "joined", "nickname": nickname, "game_id": game.game_id})

    @app.post("/api/answer")
    @limiter.limit("20/minute", key_func=security.player_or_ip)
    async def answer(request: Request, body: AnswerBody):
        received = game.answer(security.player_id(request), body.question, body.value)
        return shown({"type": "answered", "question": body.question, "value": body.value,
                      "received_us": received})

    @app.get("/api/me")
    @limiter.limit("300/minute", key_func=security.player_or_ip)
    async def me(request: Request):
        """A phone without a player cookie is told so plainly (it asks on every page load); a
        cookie that is forged or unknown is still refused (401)."""
        if security.COOKIE not in request.cookies:
            return shown({"type": "me", "joined": False})
        return shown(game.me(security.player_id(request)))

    @app.get("/api/results")
    @limiter.limit("1200/minute")
    async def results(request: Request):
        return shown(game.results())

    @app.get("/api/health")
    @limiter.limit("1200/minute")
    async def health(request: Request):
        return shown({"type": "health", "ingest": ingest.connected, "agent_alive": ingest.alive()})

    # The Live tab: the 17 jobs' day from the model, and the real starts so far today.

    @app.get("/api/schedule")
    @limiter.limit("1200/minute")
    async def get_schedule(request: Request):
        return shown(schedule.today(game.now_us()))

    @app.get("/api/starts")
    @limiter.limit("1200/minute")
    async def get_starts(request: Request):
        """Today's starts of the 17 jobs, and A, B, C of the last minute (the filter removes
        those while they are secret)."""
        now, day0 = game.now_us(), schedule.day_start_us(game.now_us())
        return shown({"type": "starts", "since_us": day0,
                      "project": db.starts("project", day0, day0 + 86_400 * schedule.US),
                      "game": db.starts("game", now - 60 * schedule.US, now + 60 * schedule.US)})

    @app.get("/stream/live", response_class=EventSourceResponse)
    async def stream_live(last_event_id: Annotated[str | None, Header()] = None):
        async for event in streams.messages(hub, game, "live", last_event_id):
            yield event

    @app.get("/stream/game", response_class=EventSourceResponse)
    async def stream_game(last_event_id: Annotated[str | None, Header()] = None):
        async for event in streams.messages(hub, game, "game", last_event_id):
            yield event

    # ---- admin (the token here; in service mode only on 127.0.0.1, never via Cloudflare) ----

    admin = [Depends(security.require_admin)]

    def status():
        return {**game.admin_status(), "ingest": ingest.status(hidden=game.state in security.HIDDEN)}

    @app.get("/api/admin/status", dependencies=admin)
    async def admin_status():
        return status()

    @app.post("/api/admin/new-game", dependencies=admin)
    async def admin_new_game():
        game.new_game()
        return status()

    @app.post("/api/admin/start", dependencies=admin)
    async def admin_start():
        game.start()
        return status()

    @app.post("/api/admin/stop", dependencies=admin)
    async def admin_stop():
        game.stop()
        return status()

    @app.post("/api/admin/reveal", dependencies=admin)
    async def admin_reveal():
        game.reveal()
        return status()

    @app.post("/api/admin/discard", dependencies=admin)
    async def admin_discard():
        game.discard()
        return status()

    @app.get("/api/admin/qr", dependencies=admin)
    async def admin_qr(request: Request):
        """The join link with the current PIN and its QR code, for the stage view: the public
        name in service mode, this run's own address in a local run."""
        base = f"https://{settings.public_host}" if settings.public_host else str(request.base_url)
        link = qr.join_link(base, game.row["pin"])
        return {"type": "qr", "game_id": game.game_id, "link": link, **qr.qr_code(link),
                "server_time_us": game.now_us()}

    # ---- pages (security.SecurityHeaders gives them their own CSP) ----

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.mount("/admin", StaticFiles(directory=ADMIN, html=True), name="admin")

    return app
