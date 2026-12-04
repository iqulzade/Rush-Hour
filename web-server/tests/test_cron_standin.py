"""docker/cron_standin.py, the cron server's stand-in in the Docker demo: what it sends is
what the app takes from job-agent (app/ingest.py's own checks), on the timers' schedules."""

import asyncio
import json
import random
import time
import types

import cron_standin as cs
from conftest import US
from team5_model import JOBS

from app import schedule
from app.ingest import valid_start, valid_watermark


def test_a_and_b_on_their_schedules_meet_at_6_mod_12():
    seconds = range(0, 240)
    assert [s for s in seconds if "a" in cs.game_jobs(s)] == list(range(2, 240, 4))
    assert [s for s in seconds if "b" in cs.game_jobs(s)] == list(range(0, 240, 6))
    assert [s for s in seconds if len(cs.game_jobs(s)) == 2] == list(range(6, 240, 12))


def test_c_falls_anywhere_in_its_10_second_slot():
    rng = random.Random(1)
    moments = [cs.c_moment_us(100, rng) for _ in range(2000)]
    assert min(moments) >= 100 * US and max(moments) < 110 * US
    assert {m // US for m in moments} == set(range(100, 110))         # every second of the slot


def test_its_messages_pass_the_apps_own_checks():
    now = time.time_ns() // 1000
    subject, payload, msg_id = cs.start("game", "a", now)
    assert subject == "jobs.start.game.a" and msg_id == payload["id"] and valid_start(payload, now)
    assert set(payload) == {"id", "job", "kind", "ts_us", "host"}          # as job-agent sends it
    beat = cs.heartbeat(now, 3, 0, now - US)
    assert valid_watermark(beat["watermark_us"], now)
    assert set(beat) == {"watermark_us", "host", "published", "duplicates", "agent_start_us"}


def test_todays_project_starts_follow_the_schedule_and_repeat_exactly():
    now = time.time_ns() // 1000
    day = schedule.today(now)
    whole_day = cs.project_starts(now, day["day_start_us"] + 24 * 3600 * US - 1)
    assert len(whole_day) == sum(len(job["today"]) for job in day["jobs"])
    assert {p["job"] for _, p, _ in whole_day} <= set(JOBS)
    so_far = cs.project_starts(now)
    assert so_far == cs.project_starts(now)                # the same ids and stamps after a restart
    assert all(p["kind"] == "project" and p["ts_us"] <= now and valid_start(p, now) for _, p, _ in so_far)
    assert [p["ts_us"] for _, p, _ in so_far] == sorted(p["ts_us"] for _, p, _ in so_far)


class FakeJetStream:
    def __init__(self):
        self.sent = []

    async def publish(self, subject, data, timeout=None, stream=None, headers=None):
        self.sent.append((subject, json.loads(data), headers, time.monotonic()))
        return types.SimpleNamespace(duplicate=False)


def test_live_a_and_b_are_stamped_in_their_own_second_and_each_second_has_a_heartbeat():
    js = FakeJetStream()

    async def run_a_while():
        task = asyncio.create_task(cs.Standin(js, random.Random(3)).run())
        await asyncio.sleep(8.5)                            # at least one A and one B (every 6 s)
        task.cancel()

    asyncio.run(run_a_while())
    game = [(p, h, at) for s, p, h, at in js.sent if s.startswith("jobs.start.game.")]
    a_b = [p for p, _, _ in game if p["job"] in ("a", "b")]
    assert {p["job"] for p in a_b} == {"a", "b"}
    for p in a_b:
        assert p["job"] in cs.game_jobs(p["ts_us"] // US)  # counted in the second it was due
        assert p["ts_us"] % US < 500_000                    # a few ms after it, here under 0.5 s
    assert all(h == {"Nats-Msg-Id": p["id"]} for p, h, _ in game)
    newest, beats = 0, []
    for subject, payload, _, at in js.sent:                 # each heartbeat: the newest A, B or C so far
        if subject.startswith("jobs.start.game."):
            newest = max(newest, payload["ts_us"])
        elif subject == "jobs.heartbeat":
            assert payload["watermark_us"] == newest
            beats.append(at)
    # As job-agent: no heartbeat before the first A, B or C (no watermark yet), then one a second.
    # How many fit in the run depends on the second it starts in: the first A or B can be 4 s away.
    assert beats and 0 <= beats[0] - game[0][2] < 1.5
    assert len(beats) >= 2 and all(0.5 < b - a < 1.5 for a, b in zip(beats, beats[1:]))
