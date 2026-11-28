"""streams.py: ids, replay or snapshot after a reconnect, and the SSE format on a real
uvicorn (with FastAPI's 15 s ping shortened for the test)."""

import asyncio
import socket
import threading
import time

import fastapi.routing
import httpx
import pytest
import uvicorn

from app import streams
from app.streams import Hub


def test_ids_and_what_a_reconnect_gets():
    hub = Hub(size=3)
    for i in range(3):
        hub.publish("live", {"type": "event", "kind": "project", "job": f"j{i}", "ts_us": i})
    _, missed, n = hub.subscribe("live", hub.event_id(1))
    assert n == 3 and [item[0] for item in missed] == [2, 3]
    assert hub.subscribe("live", hub.event_id(3))[1] == []          # nothing missed
    assert hub.subscribe("game", hub.event_id(1))[1] == []          # other channel
    hub.publish("live", {"type": "event"})                           # #1 leaves the buffer
    assert hub.subscribe("live", hub.event_id(0))[1] is None         # too old: snapshot
    for stale in ("0-1", "x", "", None, hub.event_id(99), f"{hub.run}-x"):
        assert hub.subscribe("live", stale)[1] is None               # other run, junk, future


def test_a_stream_starts_with_a_snapshot_then_new_messages(make_app):
    app = make_app()
    hub, game = app.state.hub, app.state.game

    async def run():
        gen = streams.messages(hub, game, "live")
        first = await gen.__anext__()
        hub.publish("live", {"type": "event", "kind": "project", "job": "health-check", "ts_us": 1})
        second = await asyncio.wait_for(gen.__anext__(), 1)
        await gen.aclose()
        return first, second

    first, second = asyncio.run(run())
    assert first.event == "snapshot" and first.data["state"]["state"] == "lobby"
    assert second.event == "event" and second.id == hub.event_id(hub.n)
    assert "server_time_us" in second.data
    assert hub.queues == {}                                           # unsubscribed on close


def test_a_client_that_falls_behind_is_cut_off_and_its_memory_freed(make_app):
    app = make_app()
    hub, game = app.state.hub, app.state.game

    async def run():
        gen = streams.messages(hub, game, "live")
        await gen.__anext__()                                         # the snapshot, then silence
        for i in range(streams.QUEUE_LIMIT + 1):                      # the client reads nothing
            hub.publish("live", {"type": "event", "kind": "project", "job": "j", "ts_us": i})
        assert hub.queues == {}                                       # dropped from the hub...
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), 1)                # ...and its stream ends

    asyncio.run(run())


@pytest.fixture
def server(make_app, monkeypatch):
    """(url, app): the app on a real uvicorn in a thread, on a free port."""
    monkeypatch.setattr(fastapi.routing, "_PING_INTERVAL", 0.3)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = make_app()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not srv.started:
        assert time.monotonic() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", app
    srv.should_exit = True
    thread.join(10)


def read_lines(url, path, headers=None, until=": ping"):
    lines = []
    with httpx.Client(timeout=5) as c, c.stream("GET", url + path, headers=headers or {}) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        # No cache may keep a copy, Cloudflare's included: exactly one no-store, no "no-cache".
        assert r.headers.get_list("cache-control") == ["no-store"]
        assert "content-encoding" not in r.headers                    # no compression
        assert r.headers["x-content-type-options"] == "nosniff"       # the headers layer...
        assert r.headers["x-frame-options"] == "DENY"                 # ...lets streams through
        for line in r.iter_lines():
            lines.append(line)
            if line.startswith(until) or len(lines) > 20:
                break
    return lines


@pytest.mark.parametrize("path", ["/stream/live", "/stream/game"])
def test_sse_on_the_wire_snapshot_then_ping_then_unsubscribed(server, path):
    url, app = server
    lines = read_lines(url, path, headers={"Last-Event-ID": "0-5"})     # from an earlier run
    assert lines[0] == "event: snapshot"
    assert lines[1].startswith('data: {"type":"snapshot"') or lines[1].startswith('data: {"type": "snapshot"')
    assert lines[2].startswith("id: ") and lines[3] == ""
    assert lines[-1] == ": ping"
    deadline = time.monotonic() + 5                                      # the client has hung up:
    while app.state.hub.queues and time.monotonic() < deadline:          # its queue must go
        time.sleep(0.05)
    assert app.state.hub.queues == {}
