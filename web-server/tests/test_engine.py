"""engine.py: the counted window, real counts against the model, late stamps, scores and
every state move, with a fake clock and a real (temporary) database."""

import random

import pytest
from conftest import NOW, US, FakeClock, ready
from game_model import q1 as model_q1, q2_expected as model_q2

from app.db import DB
from app.engine import (Game, GameError, late_stamps, leaderboard, real_counts, score, slow_starts,
                        window)
from app.streams import Hub


def schedule(lo, hi, rnd):
    """(job, ts_us) for every start of A, B and C in [lo, hi) seconds, stamped like the
    real journal: about 9 ms after the timer fires, B 11 ms after A when they share a
    second, C at a random moment of each 10-second slot (so it can cross into the next)."""
    out = []
    for s in range(lo, hi):
        if s % 4 == 2:
            out.append(("a", s * US + 9_000 + rnd.randrange(2_000)))
        if s % 6 == 0:
            out.append(("b", s * US + (20_000 if s % 4 == 2 else 9_000) + rnd.randrange(2_000)))
    for slot in range(lo // 10, hi // 10 + 1):
        out.append(("c", slot * 10 * US + rnd.randrange(10 * US) + 9_000))
    return sorted(out, key=lambda x: x[1])


# ---- the counted window -------------------------------------------------------------

@pytest.mark.parametrize("start, stop, want", [
    (100 * US, 160 * US, (101, 160)),                  # Start on a whole second: S is the next
    (100 * US + 999_999, 160 * US, (101, 160)),
    (100 * US + 1, 160 * US + 999_999, (101, 160)),    # Stop's own second is not counted
    (100 * US, 100 * US + 500_000, (101, 101)),        # stopped at once: an empty window
])
def test_window(start, stop, want):
    assert window(start, stop) == want


# ---- real counts ------------------------------------------------------------------------

def test_real_counts_equal_the_model_and_a_brute_force_count():
    rnd = random.Random(23)
    base = NOW // US
    for _ in range(500):
        S = base + rnd.randrange(-50_000, 50_000)
        E = S + rnd.randrange(0, 900)
        starts = schedule(S - 30, E + 30, rnd)
        q1, q2 = real_counts(starts, S, E)
        assert q1 == model_q1(S, E)
        # Brute force: every A and B start sits in its own second here, so a C start hits
        # exactly when its second is due for A (s = 2 mod 4) or B (s = 0 mod 6).
        hits = sum(1 for job, ts in starts if job == "c" and S <= ts // US < E
                   and (ts // US % 4 == 2 or ts // US % 6 == 0))
        assert q2 == hits


def test_q2_expected_value_is_close_over_many_windows():
    rnd = random.Random(301)
    total, expected = 0, 0
    for _ in range(300):
        S = NOW // US + rnd.randrange(100_000)
        E = S + 600
        total += real_counts(schedule(S - 30, E + 30, rnd), S, E)[1]
        expected += model_q2(S, E)
    assert abs(total / float(expected) - 1) < 0.05


def test_a_b_start_stamped_a_second_late_lowers_q1_and_is_listed():
    S, E = 1000, 1060
    starts = schedule(S, E, random.Random(1))
    late_ts = 1026 * US + 1_200_000                    # B due at 1026 (= 6 mod 12), 1.2 s late
    starts = [(job, late_ts if job == "b" and ts // US == 1026 else ts) for job, ts in starts]
    assert real_counts(starts, S, E)[0] == model_q1(S, E) - 1
    late, missing = late_stamps(starts, S, E)
    assert late == [{"job": "b", "due_s": 1026, "ts_us": late_ts, "delay_us": 1_200_000}]
    assert missing == [{"job": "b", "due_s": 1026}]


def test_on_time_stamps_give_no_late_stamps():
    S, E = 2000, 2120
    assert late_stamps(schedule(S, E, random.Random(2)), S, E) == ([], [])


# ---- starts more than 900 ms late (the admin page's warning) ------------------------------

def moved(starts, job, due_s, delay_us):
    """The same starts, with the one of `job` due at due_s stamped delay_us after that second."""
    return sorted(((j, due_s * US + delay_us) if j == job and ts // US == due_s else (j, ts)
                   for j, ts in starts), key=lambda x: x[1])


@pytest.mark.parametrize("delay_us, listed", [(532_900, False), (900_000, False), (900_001, True),
                                              (1_200_000, True)])
def test_a_start_more_than_900_ms_late_is_listed(delay_us, listed):
    S, E = 1000, 1060
    starts = moved(schedule(S, E + 10, random.Random(1)), "b", 1026, delay_us)
    assert slow_starts(starts, S, E, (E + 10) * US) == ([
        {"job": "b", "due_s": 1026, "ts_us": 1026 * US + delay_us, "delay_us": delay_us}] if listed else [])


def test_late_starts_count_for_the_window_by_their_due_second_or_their_stamp():
    S, E = 1000, 1060
    starts = schedule(S, E + 10, random.Random(3))
    late = slow_starts(starts + [("a", 1000 * US + 100_000)], S, E, 0)      # due at 998
    assert [(x["job"], x["due_s"], x["delay_us"]) for x in late] == [("a", 998, 2_100_000)]
    late = slow_starts(moved(starts, "a", 1058, 2_500_000), S, E, 0)        # stamped at 1060.5
    assert [(x["job"], x["due_s"], x["delay_us"]) for x in late] == [("a", 1058, 2_500_000)]
    assert slow_starts(moved(starts, "a", 1062, 950_000), S, E, 0) == []    # due after the window


def test_a_due_second_without_a_start_is_listed_once_the_journal_is_read_900_ms_past_it():
    S, E = 1000, 1060
    starts = [(job, ts) for job, ts in schedule(S, E + 10, random.Random(4))
              if not (job == "a" and ts // US == 1030)]
    assert slow_starts(starts, S, E, 1030 * US + 900_000) == []
    assert slow_starts(starts, S, E, 1030 * US + 900_001) == [
        {"job": "a", "due_s": 1030, "ts_us": None, "delay_us": None}]


def test_an_ordinary_window_has_no_late_starts():
    rnd = random.Random(5)
    for _ in range(50):
        S = NOW // US + rnd.randrange(100_000)
        E = S + rnd.randrange(0, 600)
        assert slow_starts(schedule(S, E + 10, rnd), S, E, (E + 10) * US) == []


# ---- scores -------------------------------------------------------------------------------

@pytest.mark.parametrize("answer, actual, top, want", [
    (5, 5, 1000, 1000), (4, 5, 1000, 900), (10, 5, 1000, 500), (15, 5, 1000, 0), (16, 5, 1000, 0),
    (7, 7, 2000, 2000), (6, 7, 2000, 1800), (0, 7, 2000, 600), (None, 7, 2000, 0),
])
def test_score(answer, actual, top, want):
    assert score(answer, actual, top) == want


def test_leaderboard_ties_go_to_the_earlier_last_answer():
    players = [("p1", "Ayla", 1), ("p2", "Kamal", 2), ("p3", "Leyla", 3), ("p4", "Nigar", 4)]
    answers = [("p1", 1, 5, 300), ("p1", 2, 7, 500),          # perfect, finished at 500
               ("p2", 1, 5, 100), ("p2", 2, 7, 400),          # perfect, finished at 400: first
               ("p3", 1, 4, 200)]                             # 900 + 0
    rows = leaderboard(players, answers, 5, 7)
    assert [(r["nickname"], r["total"], r["rank"]) for r in rows] == [
        ("Kamal", 3000, 1), ("Ayla", 3000, 2), ("Leyla", 900, 3), ("Nigar", 0, 4)]


# ---- the game: state moves with a fake clock -------------------------------------------------

@pytest.fixture
def game(settings):
    clock = FakeClock()
    g = Game(DB(settings.db_path), Hub(), settings, clock=clock)
    g.clock = clock
    ready(g)
    return g


def run_to(game, state):
    """Move a new game to `state` the way the admin and the deadline would."""
    clock = game.clock
    if state == "lobby":
        return
    game.start()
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


def test_a_full_game_moves_through_every_state(game):
    assert game.state == "lobby"
    run_to(game, "revealed")
    assert [t["state"] for t in game.db.transitions(game.game_id)] == [
        "lobby", "running", "guessing", "locked", "revealed"]
    game.new_game()
    assert game.state == "lobby" and game.game_id == 2


def test_every_game_has_the_pin_in_the_slides(game):
    assert game.row["pin"] == "169241"                 # the first game (made at startup) ...
    for _ in range(2):
        ready(game)                                    # a fresh clock offset and watermark for Start
        run_to(game, "revealed")
        game.new_game()
        assert game.row["pin"] == "169241"             # ... and every New game: the QR never changes
    with pytest.raises(GameError):
        game.join("000000", "Ayla")                    # it is still checked


@pytest.mark.parametrize("state, action", [
    ("lobby", "stop"), ("lobby", "reveal"), ("lobby", "new_game"),
    ("running", "start"), ("running", "reveal"), ("running", "new_game"),
    ("guessing", "start"), ("guessing", "stop"), ("guessing", "reveal"), ("guessing", "new_game"),
    ("locked", "start"), ("locked", "stop"), ("locked", "new_game"),
    ("revealed", "start"), ("revealed", "stop"), ("revealed", "reveal"), ("revealed", "discard"),
])
def test_refused_moves(game, state, action):
    run_to(game, state)
    with pytest.raises(GameError) as err:
        getattr(game, action)()
    assert err.value.status == 409
    assert game.state == state


@pytest.mark.parametrize("offset_s, age_s", [(None, 0), (0.0012, 0), (-0.0011, 0), (0.0002, 131)])
def test_start_needs_a_recent_offset_under_1_ms(game, offset_s, age_s):
    game.set_offset(offset_s, game.clock() - age_s * US)
    with pytest.raises(GameError):
        game.start()
    assert game.state == "lobby"


@pytest.mark.parametrize("age_us, allowed", [(0, True), (5 * US, True), (10 * US, True),
                                             (10 * US + 1, False), (3600 * US, False)])
def test_start_needs_a_watermark_at_most_10_s_old(game, age_us, allowed):
    game.clock.t += age_us                           # the watermark stays where it was
    game.set_offset(0.0002, game.clock())
    if allowed:
        game.start()
        assert game.state == "running"
        return
    with pytest.raises(GameError) as err:
        game.start()
    assert err.value.status == 409 and game.state == "lobby"
    assert err.value.reason == ("Start needs job-agent's watermark at most 10 s old; "
                                f"it is {age_us / US:.1f} s old")
    game.set_watermark(game.clock())                 # job-agent reads again
    game.start()
    assert game.state == "running"


def test_start_is_refused_without_any_heartbeat_and_every_reason_is_given(settings):
    g = Game(DB(settings.db_path), Hub(), settings, clock=FakeClock())
    with pytest.raises(GameError) as err:
        g.start()
    assert err.value.reason == (
        "Start needs the clock offset to 10.13.2.4 measured in the last 130 s and under 1.0 ms; it is unknown. "
        "Start needs job-agent's watermark at most 10 s old; there is no heartbeat from job-agent yet")
    assert g.admin_status()["start_refused"] == err.value.reason
    g.set_offset(0.0002, g.now_us() - 140 * US)
    assert "it is +0.200 ms, measured 140 s ago. Start needs" in g.admin_status()["start_refused"]


@pytest.mark.parametrize("state", ["running", "guessing", "locked", "revealed", "discarded"])
def test_start_refused_is_shown_in_lobby_only(game, state):
    if state == "discarded":
        game.discard()
    else:
        run_to(game, state)
    game.clock.advance(60)                           # the watermark is old by now
    status = game.admin_status()
    assert status["state"] == state and status["start_refused"] is None and not status["can"]["start"]


def test_the_deadline_is_30_s_after_stop_and_strict(game):
    run_to(game, "guessing")
    game.db.add_player("p", game.game_id, "Ayla", "ayla", game.clock())
    deadline = game.row["deadline_us"]
    assert deadline - game.row["stop_us"] == 30 * US
    game.clock.t = deadline - 1
    game.lock_if_due()
    assert game.state == "guessing"
    game.answer("p", 1, 5)                            # 1 us before the deadline: taken
    game.clock.t = deadline
    with pytest.raises(GameError):
        game.answer("p", 2, 7)                        # at the deadline: refused
    game.lock_if_due()
    assert game.state == "locked"


def test_reveal_waits_for_the_watermark_and_warns_after_stop_plus_6_s(game):
    run_to(game, "guessing")
    stop = game.row["stop_us"]
    game.set_watermark(stop + US - 1)
    game.clock.t = stop + 6 * US - 1
    assert game.counts_warning() is None
    game.clock.t = stop + 6 * US
    assert game.counts_warning() == ("counts not final: job-agent has sent no game start stamped "
                                     "Stop + 1 s or later")
    game.clock.advance(60)
    game.lock_if_due()
    with pytest.raises(GameError):
        game.reveal()
    game.set_watermark(stop + US)
    game.reveal()
    assert game.state == "revealed"


def test_a_restart_after_the_deadline_locks_the_game(settings):
    clock = FakeClock()
    g = Game(DB(settings.db_path), Hub(), settings, clock=clock)
    ready(g)
    g.start()
    clock.advance(30)
    g.stop()
    g.db.close()
    clock.advance(61)                                 # the app was down past the deadline
    g2 = Game(DB(settings.db_path), Hub(), settings, clock=clock)
    assert g2.state == "guessing"
    g2.startup()
    assert g2.state == "locked"
    assert g2.db.transitions(g2.game_id)[-1]["by"] == "restart"


def test_results_use_plain_stamps_and_show_the_model_only_beside_them(game):
    start = game.clock()
    game.start()
    S, E = window(start, start + int(60.4 * US))
    rows = [(f"id{i}", "game", job, ts, "h", "", i, ts) for i, (job, ts)
            in enumerate(schedule(S - 20, E + 20, random.Random(5)))]
    game.db.add_events(rows)
    run_to_stop = start + int(60.4 * US)
    game.clock.t = run_to_stop
    game.stop()
    game.db.add_player("p", game.game_id, "Ayla", "ayla", game.clock())
    game.answer("p", 1, model_q1(S, E))
    game.clock.advance(60)
    game.lock_if_due()
    game.set_watermark(run_to_stop + 2 * US)
    game.reveal()
    r = game.results()
    assert (r["window"]["S"], r["window"]["E"]) == (S, E)
    assert r["q1"] == {"model": model_q1(S, E), "log": model_q1(S, E), "differs": False}
    assert r["q2"]["log"] == real_counts([(j, t) for _, _, j, t, *_ in rows], S, E)[1]
    assert len(r["meetings"]) == r["q1"]["log"] and len(r["c_hits"]) == r["q2"]["log"]
    assert r["leaderboard"][0] == {"rank": 1, "nickname": "Ayla", "answer1": model_q1(S, E),
                                   "answer2": None, "score1": 1000, "score2": 0, "total": 1000,
                                   "answered_s": 0.0}         # answered right at Stop
    assert "player_id" not in str(r)                  # ids stay on the server


def test_results_list_every_player_with_the_seconds_from_stop_to_their_last_answer(game):
    game.start()
    game.clock.advance(30)
    game.stop()
    stop = game.row["stop_us"]
    for i in range(12):                               # more than the 10 the phones showed before
        game.db.add_player(f"p{i}", game.game_id, f"P{i:02d}", f"p{i:02d}", game.clock())
    for i in range(11):                               # the same points; P11 never answers
        game.clock.t = stop + (i + 1) * 1_234_567
        game.answer(f"p{i}", 1, 0)
    game.clock.t = stop + 61 * US
    game.lock_if_due()
    game.set_watermark(stop + 2 * US)
    game.reveal()
    board = game.results()["leaderboard"]
    assert [row["nickname"] for row in board] == [f"P{i:02d}" for i in range(12)]   # ties: the earlier answer first
    assert [row["rank"] for row in board] == list(range(1, 13))
    times = [row["answered_s"] for row in board]       # cut to the millisecond, not rounded:
    assert times == [1.234, 2.469, 3.703, 4.938, 6.172, 7.407, 8.641, 9.876, 11.111, 12.345, 13.58, None]
    assert times[0] != round(1_234_567 / US, 3)        # 1.234567 s is 1.234, not 1.235


def store(game, starts):
    game.db.add_events([(f"id-{job}-{ts}", "game", job, ts, "h", "", i, ts)
                        for i, (job, ts) in enumerate(starts)])


def test_the_admin_page_warns_about_a_start_over_900_ms_late(game):
    game.start()
    S = game.row["start_us"] // US + 1
    due = next(s for s in range(S + 5, S + 20) if s % 12 == 6)          # A and B meet here
    starts = moved(schedule(S, S + 80, random.Random(6)), "b", due, 950_000)
    seen = {}

    def look():
        """The status once everything up to now is stored and read."""
        now = game.clock()
        store(game, [x for x in starts if x[1] <= now])                  # stored once each
        game.set_watermark(max(ts for _, ts in starts if ts <= now))
        return game.admin_status()

    game.clock.t = due * US + 900_000
    seen["before"] = look()
    game.clock.advance(5)
    seen["running"] = look()
    game.clock.t = game.row["start_us"] + 60 * US
    game.stop()
    game.clock.advance(5)
    seen["guessing"] = look()
    game.clock.advance(60)
    game.lock_if_due()
    seen["locked"] = look()
    game.reveal()
    seen["revealed"] = look()

    assert seen["before"]["late_warning"] is None
    text = ("1 A or B start of this game was more than 900 ms late "
            "(at 1000 ms a start counts in the wrong second)")
    for state in ("running", "guessing", "locked"):                      # no job, no time
        assert (seen[state]["state"], seen[state]["late_warning"]) == (state, text)
        assert seen[state]["late_starts"] is None
    assert seen["revealed"]["late_warning"] == text
    assert seen["revealed"]["late_starts"] == [
        {"job": "b", "due_s": due, "ts_us": due * US + 950_000, "delay_us": 950_000}]
    q1 = game.results()["q1"]
    assert q1["log"] == q1["model"]                                      # the counts are unchanged


def test_a_start_due_in_the_last_second_is_listed_with_its_real_stamp(game):
    game.start()
    S = game.row["start_us"] // US + 1
    due = next(s for s in range(S + 40, S + 60) if s % 4 == 2)
    E = due + 1                                                          # Stop in the next second
    starts = moved(schedule(S, E + 20, random.Random(7)), "a", due, 1_200_000)
    game.clock.t = E * US + 100_000
    game.stop()
    game.clock.advance(60)
    game.lock_if_due()
    store(game, starts)
    game.set_watermark(starts[-1][1])
    game.reveal()
    assert game.admin_status()["late_starts"] == [
        {"job": "a", "due_s": due, "ts_us": E * US + 200_000, "delay_us": 1_200_000}]


def test_no_late_warning_without_a_window(game):
    assert game.admin_status()["late_warning"] is None                   # Lobby
    game.start()
    game.clock.advance(30)
    game.set_watermark(game.clock())                                     # nothing started in 30 s ...
    assert game.admin_status()["late_warning"].startswith("11 A or B starts of this game were")
    game.discard()                                                       # ... and it was discarded
    assert game.admin_status()["late_warning"] is None


@pytest.mark.parametrize("state", ["lobby", "running", "guessing", "locked"])
def test_discard_ends_any_unfinished_game_without_results(game, state):
    run_to(game, state)
    game.db.add_player("p", game.game_id, "Ayla", "ayla", game.clock())
    game.discard()
    assert game.state == "discarded" and game._deadline is None
    assert game.db.transitions(game.game_id)[-1] == {"state": "discarded", "at_us": game.clock(), "by": "admin"}
    with pytest.raises(GameError) as err:
        game.results()
    assert (err.value.status, err.value.reason) == (404, "no results: the game was discarded")
    with pytest.raises(GameError):
        game.answer("p", 1, 5)
    with pytest.raises(GameError):
        game.join(game.row["pin"], "Kamal")
    with pytest.raises(GameError):
        game.discard()                               # once is enough
    old = game.game_id
    game.new_game()
    assert game.state == "lobby" and game.game_id == old + 1


def test_a_player_of_an_old_game_cannot_answer_in_the_new_one(game):
    game.db.add_player("old", game.game_id, "Ayla", "ayla", game.clock())
    game.discard()
    game.new_game()
    run_to(game, "guessing")
    with pytest.raises(GameError) as err:
        game.answer("old", 1, 5)
    assert err.value.status == 401
