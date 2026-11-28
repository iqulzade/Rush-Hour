"""app/schedule.py (the Live tab's day of the 17 jobs) against brute force over the model's own
week lists (team5_model.JOBS with NEW_TIMES), on every day of a week; and /api/starts."""

import math
from datetime import datetime, timedelta, timezone

import pytest
from conftest import NOW, US, ready, start_msg
from fastapi.testclient import TestClient

from app import schedule
from app.schedule import minute_of, model, us_of

BAKU = timezone(timedelta(hours=4))                       # the test's own, not the module's

WEEK_LISTS = {**model.JOBS, **model.NEW_TIMES}            # start minutes of one week, from Monday 00:00
WEEK_SETS = {job: set(w) for job, w in WEEK_LISTS.items()}


def baku_us(y, mo, d, h=0, mi=0, s=0):
    return int(datetime(y, mo, d, h, mi, s, tzinfo=BAKU).timestamp() * US)


DAYS = [baku_us(2026, 11, 23 + d, 17, 20, 30) for d in range(7)]   # Mon 23 .. Sun 29 Nov, 17:20:30


def jobs_at(t):
    return {job for job, w in WEEK_SETS.items() if t % model.WEEK in w}


def test_minutes_count_from_the_models_epoch():
    assert us_of(0) == 1_791_748_800 * US                             # 11 Oct 2026 20:00 UTC = 12 Oct 00:00 Baku
    assert minute_of(NOW) == model.minute("2026-11-23 17:20")         # conftest's NOW, a fixed Unix time
    assert us_of(0) == baku_us(2026, 10, 12)
    assert minute_of(baku_us(2026, 11, 13, 0, 19, 59)) == model.minute("2026-11-13 00:19")
    for t in (0, 59, 60, 1439, 1440, 12345, 7 * model.WEEK + 3):
        assert minute_of(us_of(t)) == t and minute_of(us_of(t) + 59_999_999) == t
    assert schedule.day_start_us(baku_us(2026, 11, 28, 23, 59, 59)) == baku_us(2026, 11, 28)


def test_the_cron_lines_name_the_17_jobs():
    assert set(schedule.CRON) == set(model.JOBS) and len(schedule.CRON) == 17


@pytest.mark.parametrize("now", DAYS, ids=[f"day{d}" for d in range(7)])
def test_today_matches_the_week_lists(now):
    out = schedule.today(now)
    t_now = minute_of(now)
    day0 = t_now - t_now % model.DAY
    w0 = day0 % model.WEEK
    expect = {job: sorted(w - w0 for w in ws if w0 <= w < w0 + model.DAY) for job, ws in WEEK_LISTS.items()}
    assert out["day_start_us"] == us_of(day0)
    assert {j["job"]: j["today"] for j in out["jobs"]} == expect
    assert {j["job"] for j in out["jobs"] if j["heavy"]} == set(model.HEAVY)
    crowd = {}
    for job, minutes in expect.items():
        for m in minutes:
            crowd.setdefault(m, set()).add(job)
    assert [(s["minute"], s["jobs"]) for s in out["shared"]] == \
        [(m, sorted(js)) for m, js in sorted(crowd.items()) if len(js) >= 2]
    for s in out["shared"]:
        assert s["at_us"] == us_of(day0 + s["minute"]) and s["heavy"] == bool(set(s["jobs"]) & set(model.HEAVY))


@pytest.mark.parametrize("now", DAYS, ids=[f"day{d}" for d in range(7)])
def test_the_next_rush_hours_are_the_next_shared_minutes(now):
    out = schedule.today(now)
    t, found, heavy = minute_of(now) + 1, [], None
    while len(found) < schedule.NEXT or heavy is None:
        js = jobs_at(t)
        if len(js) >= 2:
            found.append((us_of(t), sorted(js)))
            heavy = heavy or ((us_of(t), sorted(js)) if js & set(model.HEAVY) else None)
        t += 1
    assert [(n["at_us"], n["jobs"]) for n in out["next"]] == found[:schedule.NEXT]
    assert (out["next_heavy"]["at_us"], out["next_heavy"]["jobs"]) == heavy and out["next_heavy"]["heavy"]
    assert all(n["at_us"] > now for n in out["next"])                # a minute already begun is not "next"


@pytest.mark.parametrize("now", [DAYS[0], DAYS[6]], ids=["monday", "sunday"])
def test_every_pair_follows_the_gcd_rule_and_meets_first_where_brute_force_says(now):
    out = schedule.today(now)
    t_now = minute_of(now)
    by = {c.name: c for c in model.V_NEW}
    assert len(out["pairs"]) == len(by) * (len(by) - 1) // 2
    for p in out["pairs"]:
        u, v = by[p["u"]], by[p["v"]]
        first = next((t for t in range(t_now + 1, t_now + 1 + model.WEEK)
                      if (t - u.a) % u.p == 0 and (t - v.a) % v.p == 0), None)
        assert p["meets"] == (first is not None), (p["u"], p["v"])
        assert p["gcd"] == math.gcd(u.p, v.p) and p["diff"] == u.a - v.a
        assert p["meets"] == (p["diff"] % p["gcd"] == 0)                     # the rule itself
        if first is not None:
            assert p["next_us"] == us_of(first) and p["every"] == math.lcm(u.p, v.p)


def test_nothing_about_the_game_jobs():
    out = schedule.today(DAYS[0])
    assert len(out["jobs"]) == 17 and not {"a", "b", "c"} & {j["job"] for j in out["jobs"]}


# ---- /api/starts ------------------------------------------------------------------------------

def test_starts_of_today_and_a_b_c_of_the_last_minute(make_app, clock):
    app = make_app()
    now = clock()
    day0 = schedule.day_start_us(now)
    app.state.ingest.handle([
        start_msg("health-check", day0 - 1, kind="project", seq=1),      # yesterday
        start_msg("health-check", day0, kind="project", seq=2),
        start_msg("db-backup", now - 5 * US, kind="project", seq=3),
        start_msg("a", now - 61 * US, seq=4),                            # over a minute ago
        start_msg("b", now - 30 * US, seq=5),
    ])
    with TestClient(app) as client:
        r = client.get("/api/starts").json()
    assert r["type"] == "starts" and r["since_us"] == day0
    assert r["project"] == [["health-check", day0], ["db-backup", now - 5 * US]]
    assert r["game"] == [["b", now - 30 * US]]


def test_no_game_starts_while_the_game_runs(make_app, clock):
    app = make_app()
    game = app.state.game
    ready(game)
    app.state.ingest.handle([start_msg("b", clock() - 3 * US, seq=1),
                             start_msg("health-check", clock() - 2 * US, kind="project", seq=2)])
    game.start()
    with TestClient(app) as client:
        r = client.get("/api/starts").json()
    assert "game" not in r and r["project"] == [["health-check", clock() - 2 * US]]
