"""The Live tab's schedule of the 17 project jobs, from the report's model
(shared/team5_model.py, which stays as it is) and its own functions: the run classes of
the current schedule V_NEW, today's start minutes, the minutes in which two or more jobs
start (shared minutes), the gcd rule for every pair of classes with the next meeting (CRT),
and the next rush hours.

Minutes count as in the model: t is minutes since Monday 12 Oct 2026 00:00, Baku time
(UTC+4, no daylight saving). Nothing here is about the game jobs A, B, C.
"""

import sys
from datetime import datetime, timedelta, timezone
from itertools import combinations
from math import gcd
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "shared"))
import team5_model as model  # noqa: E402

US = 1_000_000
BAKU = timezone(timedelta(hours=4))
NEXT = 5                                     # rush hours listed ahead

# Each job's schedule as written on the cron server (the comments of team5_model.JOBS,
# with the two lines of NEW_TIMES); tests/test_schedule.py checks the names.
CRON = {
    "health-check": "*/5 * * * *",
    "sysstat-collect": "timer *:00/10",
    "cron-hourly": "17 * * * *",
    "offsite-sync": "30 2,8,14,20 * * *",
    "shift-report": "0 */8 * * *",
    "cert-renew": "43 0,12 * * *",
    "db-backup": "0 2 * * *",
    "dpkg-db-backup": "timer 00:00",
    "sysstat-rotate": "timer 00:00",
    "sysstat-summary": "timer 00:07",
    "e2scrub-reap": "10 3 * * *",
    "cron-daily": "25 6 * * *",
    "five-hour-test": "0 */5 * * *",
    "weekly-report": "0 8 * * 1",
    "db-maintenance": "30 1 * * 0",
    "e2scrub-weekly": "30 3 * * 0",
    "cron-weekly": "47 6 * * 7",
}


def minute_of(us):
    """The model's minute t of a server time in microseconds."""
    local = datetime.fromtimestamp(us / US, BAKU).replace(tzinfo=None)
    return int((local - model.EPOCH).total_seconds() // 60)


def us_of(t):
    """The server time (microseconds) at which minute t begins."""
    return round((model.EPOCH + timedelta(minutes=t)).replace(tzinfo=BAKU).timestamp() * US)


def day_start_us(now_us):
    """Server time of today's 00:00 in Baku."""
    t = minute_of(now_us)
    return us_of(t - t % model.DAY)


def crowds(lo, hi):
    """{t: set of jobs} for the minutes in [lo, hi) in which at least one job starts."""
    at = {}
    for c in model.V_NEW:
        for t in model.starts(c, lo, hi):
            at.setdefault(t, set()).add(c.job)
    return at


def rush_hour(t, jobs):
    return {"at_us": us_of(t), "jobs": sorted(jobs), "heavy": any(j in model.HEAVY for j in jobs)}


def today(now_us):
    """What the Live tab draws for the day of now_us."""
    t_now = minute_of(now_us)
    day0 = t_now - t_now % model.DAY
    jobs = {}
    for c in model.V_NEW:
        job = jobs.setdefault(c.job, {"job": c.job, "cron": CRON[c.job], "heavy": c.job in model.HEAVY,
                                      "classes": [], "today": []})
        job["classes"].append({"name": c.name, "p": c.p, "a": c.a, "every": model.describe(c.p),
                               "at": model.clock(c)})
        job["today"] += [t - day0 for t in model.starts(c, day0, day0 + model.DAY)]
    for job in jobs.values():
        job["today"].sort()

    shared = [{"minute": t - day0, **rush_hour(t, js)}
              for t, js in sorted(crowds(day0, day0 + model.DAY).items()) if len(js) >= 2]

    pairs = []
    for u, v in combinations(model.V_NEW, 2):
        pair = {"u": u.name, "v": v.name, "gcd": gcd(u.p, v.p), "diff": u.a - v.a, "meets": model.meets(u, v)}
        if pair["meets"]:
            r, L = model.crt([u, v])
            pair.update(every=L, next_us=us_of(model.first_meeting(r, L, t_now + 1)))
        pairs.append(pair)

    ahead = [(t, js) for t, js in sorted(crowds(t_now + 1, t_now + 1 + model.WEEK).items()) if len(js) >= 2]
    heavy = next(((t, js) for t, js in ahead if any(j in model.HEAVY for j in js)), None)
    return {
        "type": "schedule",
        "day_start_us": us_of(day0),
        "jobs": list(jobs.values()),
        "shared": shared,
        "pairs": pairs,
        "next": [rush_hour(t, js) for t, js in ahead[:NEXT]],
        "next_heavy": rush_hour(*heavy) if heavy else None,
    }
