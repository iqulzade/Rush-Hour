"""Rule 4: in Running, Guessing and Locked nothing about A, B, C leaves the server.

Every public route (taken from app.routes, so a new route cannot be missed) and both
streams, new connections and reconnects, are tried in every state while A, B and C
starts arrive."""

import asyncio
import re

import pytest
from conftest import US, ready, start_msg
from fastapi.testclient import TestClient

from app import streams
from app.security import HIDDEN

STATES = ("lobby", "running", "guessing", "locked", "revealed", "discarded")
PAGES = {("GET", "/")}                   # files from disk, the same in every state (tested below)
PUBLIC = {("GET", "/api/state"), ("POST", "/api/join"), ("POST", "/api/answer"), ("GET", "/api/me"),
          ("GET", "/api/results"), ("GET", "/api/health"), ("GET", "/api/schedule"), ("GET", "/api/starts"),
          ("GET", "/stream/live"), ("GET", "/stream/game")} | PAGES
SECRET_KEYS = {"q1", "q2", "timeline", "meetings", "c_hits", "late_stamps", "missing",
               "late_starts", "late_warning", "leaderboard", "guesses", "score"}


def leaks(obj):
    """What in a payload would tell about A, B, C: a game event, a count, a result."""
    if isinstance(obj, dict):
        if obj.get("type") == "event" and obj.get("kind") == "game":
            return f"an event of job {obj.get('job')}"
        if obj.get("type") == "starts" and obj.get("game"):
            return "game starts in a list of starts"
        if obj.get("type") in ("results", "counts", "model"):
            return f"a {obj['type']} message"
        for key, value in obj.items():
            if key in SECRET_KEYS:
                return f"the field {key!r}"
            if found := leaks(value):
                return found
    elif isinstance(obj, list):
        for value in obj:
            if found := leaks(value):
                return found
    return None


def drive(game, clock, state):
    """Move the game to `state`, as the admin and the deadline would."""
    if state == "lobby":
        return
    game.start()
    if state == "discarded":
        game.discard()                    # ended during Running: the game is void
        return
    if state == "running":
        return
    clock.advance(60.3)
    game.stop()
    if state == "guessing":
        return
    clock.advance(60)
    game.lock_if_due()
    if state == "locked":
        return
    game.set_watermark(game.row["stop_us"] + 2 * US)
    game.reveal()


def abc(clock, seq):
    """A, B and C starts stamped now, and a project job start."""
    t = clock()
    return [start_msg("a", t + 9_000, seq=seq), start_msg("b", t + 20_000, seq=seq + 1),
            start_msg("c", t + 400_000, seq=seq + 2),
            start_msg("health-check", t + 50_000, kind="project", seq=seq + 3)]


def test_the_public_routes_are_exactly_the_ones_checked_here(make_app):
    app = make_app()
    routes = {(method, route.path) for route in app.routes if getattr(route, "methods", None)
              for method in route.methods if not route.path.startswith("/api/admin/")}
    assert routes == PUBLIC


@pytest.mark.parametrize("state", STATES)
def test_rest_routes_in_every_state(make_app, clock, state):
    app = make_app()
    game, ingest = app.state.game, app.state.ingest
    ready(game)
    with TestClient(app) as client:
        pin = game.row["pin"]
        assert client.post("/api/join", json={"pin": pin, "nickname": "Ayla"}).status_code == 200
        ingest.handle(abc(clock, 1))
        drive(game, clock, state)
        ingest.handle(abc(clock, 10))
        bodies = {}
        for method, path in sorted(PUBLIC - PAGES):
            if path.startswith("/stream/"):
                continue                                  # the streams are tried below
            if method == "GET":
                bodies[path] = client.get(path).json()
            elif path == "/api/join":
                bodies[path] = client.post(path, json={"pin": pin, "nickname": "Kamal"}).json()
            else:
                bodies[path] = client.post(path, json={"question": 1, "value": 3}).json()
    found = {path: leaks(body) for path, body in bodies.items() if leaks(body)}
    if state in HIDDEN:
        assert found == {}
    elif state == "revealed":                             # shown once revealed, on purpose
        assert set(found) == {"/api/results", "/api/me", "/api/starts"}
        assert bodies["/api/results"]["type"] == "results" and "score" in bodies["/api/me"]
    else:                                                 # Lobby, Discarded: A, B, C may be shown
        assert set(found) == {"/api/starts"}


# What would tell how often A and B, or C with them, start in the same second: the model's
# answers to the two questions. A page file says only what the presenters show anyway.
MODEL_HINTS = re.compile(r"mod(ulo)?\s*12|≡\s*6|\b(5|five)\s+times\b|\b1\s*/\s*3\b|one in three|"
                         r"\b20 of 60\b|probability", re.IGNORECASE)


def test_the_page_files_hold_no_answer_of_the_model():
    from app.main import ADMIN, STATIC
    files = [f for root in (STATIC, ADMIN) for f in sorted(root.rglob("*"))
             if f.suffix in (".html", ".js", ".css", ".svg") and "vendor" not in f.relative_to(root).parts]
    assert len(files) >= 15
    found = {f.name: m.group(0) for f in files if (m := MODEL_HINTS.search(f.read_text(encoding="utf-8")))}
    assert found == {}
    assert MODEL_HINTS.search("A and B start together 5 times a minute")         # the check is not blind


@pytest.mark.parametrize("state", STATES)
def test_the_pages_are_the_files_on_disk_in_every_state(make_app, clock, state):
    """The pages hold no game data: whatever the state, the server sends the same file."""
    from app.main import STATIC
    app = make_app()
    game, ingest = app.state.game, app.state.ingest
    ready(game)
    ingest.handle(abc(clock, 1))
    drive(game, clock, state)
    with TestClient(app) as client:
        for _, path in sorted(PAGES):
            assert client.get(path).content == (STATIC / "index.html").read_bytes()


@pytest.mark.parametrize("channel", ("live", "game"))
@pytest.mark.parametrize("state", STATES)
def test_streams_in_every_state(make_app, clock, state, channel):
    app = make_app()
    game, hub, ingest = app.state.game, app.state.hub, app.state.ingest
    ready(game)
    ingest.handle(abc(clock, 1))                          # in Lobby, A, B, C may be shown
    drive(game, clock, state)

    async def run():
        out = []
        new = streams.messages(hub, game, channel)                         # a new connection
        out.append((await new.__anext__()).data)
        again = streams.messages(hub, game, channel, hub.event_id(0))      # a reconnect: replays all
        ingest.handle(abc(clock, 10))
        for gen in (new, again):
            try:
                while True:
                    out.append((await asyncio.wait_for(gen.__anext__(), 0.1)).data)
            except asyncio.TimeoutError:
                pass
        return out

    out = asyncio.run(run())
    found = [leaks(m) for m in out if leaks(m)]
    if state in HIDDEN:
        assert found == []
    elif channel == "live":
        assert any(m.get("kind") == "game" for m in out)  # shown again outside the game
    assert all("server_time_us" in m for m in out)


def test_an_event_queued_before_start_is_dropped_if_handed_on_after(make_app, clock):
    app = make_app()
    game, hub, ingest = app.state.game, app.state.hub, app.state.ingest
    ready(game)

    async def run():
        gen = streams.messages(hub, game, "live")
        await gen.__anext__()                             # the snapshot
        ingest.handle([start_msg("a", clock() + 9_000)])  # queued while in Lobby...
        game.start()                                      # ...and Start comes first
        out = []
        try:
            while True:
                out.append((await asyncio.wait_for(gen.__anext__(), 0.1)).data)
        except asyncio.TimeoutError:
            pass
        return out

    out = asyncio.run(run())
    assert [(m["type"], m.get("state")) for m in out] == [("state", "running")]
