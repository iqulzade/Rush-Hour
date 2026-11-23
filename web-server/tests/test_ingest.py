"""ingest.py: each start stored once, the watermark after the commit, bad messages ignored."""

import pytest
from conftest import NOW, US, Msg, heartbeat_msg, start_msg

from app.db import DB
from app.engine import Game
from app.ingest import Ingest
from app.streams import Hub


@pytest.fixture
def parts(settings, clock):
    db, hub = DB(settings.db_path), Hub()
    game = Game(db, hub, settings, clock=clock)
    return db, hub, game, Ingest(settings, db, hub, game, clock=clock)


def events(hub):
    return [m for _, _, m in hub.buffer if m["type"] == "event"]


def test_each_start_is_stored_and_passed_on_once(parts):
    db, hub, _, ingest = parts
    a = start_msg("a", NOW + 9_000, event_id="cursor-1")
    assert len(ingest.handle([a, a])) == 1
    assert ingest.handle([a]) == []                   # redelivered later: nothing new
    assert db.count_events() == 1 and len(events(hub)) == 1
    assert events(hub)[0] == {"type": "event", "kind": "game", "job": "a", "ts_us": NOW + 9_000,
                              "server_time_us": events(hub)[0]["server_time_us"]}


def test_the_watermark_counts_only_after_the_commit(parts, clock, monkeypatch):
    db, _, game, ingest = parts
    ingest.handle([start_msg("a", NOW + 9_000), heartbeat_msg(NOW + 500_000)])
    assert game.watermark_us == NOW + 500_000
    clock.advance(4)
    monkeypatch.setattr(db, "add_events", lambda rows: (_ for _ in ()).throw(RuntimeError("disk full")))
    with pytest.raises(RuntimeError):
        ingest.handle([start_msg("b", NOW + 2 * US), heartbeat_msg(NOW + 3 * US)])
    assert game.watermark_us == NOW + 500_000          # not moved past the lost event
    ingest.handle([heartbeat_msg(NOW + 100)])
    assert game.watermark_us == NOW + 500_000          # never moves back


@pytest.mark.parametrize("ts_us", [10**30, 0, -5, 1_600_000_000 * US, NOW + 61 * US])
def test_out_of_range_stamps_are_refused_and_the_batch_still_goes_in(parts, ts_us):
    db, _, _, ingest = parts
    bad = start_msg("a", ts_us, event_id="bad")
    good = start_msg("b", NOW + 20_000, event_id="good")
    assert [row[0] for row in ingest.handle([bad, good])] == ["good"]   # no exception: acked
    assert db.count_events() == 1


@pytest.mark.parametrize("watermark, taken", [(NOW + 2 * US, True), (NOW + 2 * US + 1, False),
                                              (10**30, False), (0, False), ("1", False)])
def test_a_watermark_ahead_of_server_time_is_refused(parts, watermark, taken):
    _, _, game, ingest = parts
    ingest.handle([Msg("jobs.heartbeat", {"watermark_us": watermark, "host": "ubuntu-server"})])
    assert (game.watermark_us == watermark) is taken


@pytest.mark.parametrize("msg", [
    Msg("jobs.start.game.a", b"not json"),
    Msg("jobs.start.game.a", {"id": "x", "job": "b", "kind": "game", "ts_us": 1, "host": "h"}),
    Msg("jobs.start.game.a", {"id": "x", "job": "a", "kind": "game", "ts_us": "1", "host": "h"}),
    Msg("jobs.start.game.a", {"id": "", "job": "a", "kind": "game", "ts_us": 1, "host": "h"}),
    Msg("jobs.start.other.a", {"id": "x", "job": "a", "kind": "other", "ts_us": 1, "host": "h"}),
    Msg("jobs.start.game.a", ["a", "list"]),
    Msg("jobs.heartbeat", {"host": "h"}),
    Msg("jobs.something", {"id": "x"}),
])
def test_bad_messages_are_ignored(parts, msg):
    db, hub, game, ingest = parts
    assert ingest.handle([msg]) == []
    assert db.count_events() == 0 and events(hub) == [] and game.watermark_us is None


def test_note_and_event_age(parts, clock):
    _, hub, _, ingest = parts
    clock.t = NOW + 25_000
    ingest.handle([start_msg("sysstat-collect", NOW + 3_000, kind="project", note="after boot")])
    assert events(hub)[0]["note"] == "after boot"
    assert list(ingest.ages_us) == [22_000]


def test_status_leaves_out_what_ticks_with_a_b_c_during_a_game(parts):
    *_, ingest = parts
    ingest.handle([start_msg("a", NOW + 9_000)])
    assert {"events_stored", "agent", "event_age_ms"} <= ingest.status(hidden=False).keys()
    assert not {"events_stored", "agent", "event_age_ms"} & ingest.status(hidden=True).keys()
