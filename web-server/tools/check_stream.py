"""Diagnosis: read the JOBS stream with the app password from secrets/dev.env.

    web-server\\.venv\\Scripts\\python web-server\\tools\\check_stream.py starts FROM TO [SCAN_FILE]
    web-server\\.venv\\Scripts\\python web-server\\tools\\check_stream.py lateness [HOURS]

starts     runs nats/check_starts.py as it is: every start in [FROM, TO) stored once, A, B
           and C on schedule, the heartbeats (its help says more)
lateness   how long after their due second A and B were stamped in the last HOURS (24):
           median, 99th percentile and maximum, for starts alone in their second and for
           the seconds A and B share (s = 6 mod 12), and the 20 latest

The rule for scripts that load dev.env (root CLAUDE.md, rule 7): committed in tools/, seen
by the user before it runs, only reads the stream, never prints or logs a value. This one
reads through a consumer of its own, which it removes at the end. NATS lets the user `app`
read JOBS and manage its consumers, never publish to it or change it.
"""

import asyncio
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from statistics import median

import nats

WEB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WEB / "tools"), str(WEB / "nats")]
import check_starts                                                # noqa: E402
from check_starts import URL, US, read_stream, stamp_delay_us      # noqa: E402
from run_app import load_secrets                                   # noqa: E402

NEAR_S = 10        # a stamp this close to a start of job-agent is marked: a deploy delays stamps
LIMITS_MS = (100, 500, 900)


def delays(starts, agent_starts_us):
    """(delay_ms, job, due_s, shared, near a deploy) of each A or B start, the latest first.

    starts: (job, ts_us). A second is shared if A and B are both due in it."""
    out = []
    for job, ts in starts:
        delay = stamp_delay_us(job, ts)
        due = (ts - delay) // US
        near = any(abs(ts - t) <= NEAR_S * US for t in agent_starts_us)
        out.append((delay / 1000, job.upper(), due, due % 12 == 6, near))
    return sorted(out, reverse=True)


def line(label, rows):
    d = sorted(r[0] for r in rows)
    if not d:
        return f"{label:28}{0:8}"
    return (f"{label:28}{len(d):8}{median(d):9.1f}{d[int(0.99 * (len(d) - 1))]:9.1f}{d[-1]:9.1f}"
            + "".join(f"{sum(x > ms for x in d):9}" for ms in LIMITS_MS))


def report(rows):
    """The lines of the lateness report."""
    out = [f"{'delay in ms':28}{'starts':>8}{'median':>9}{'99 %':>9}{'max':>9}"
           + "".join(f"{'>' + str(ms):>9}" for ms in LIMITS_MS)]
    for job in "AB":
        for shared in (False, True):
            out.append(line(f"{job}, {'shared second' if shared else 'alone in its second'}",
                            [r for r in rows if r[1] == job and r[3] == shared]))
    out.append(line("all", rows))
    out.append(line("all, no deploy near", [r for r in rows if not r[4]]))
    out.append("")
    out.append("the 20 latest:")
    for ms, job, due, shared, near in rows[:20]:
        out.append(f"  {datetime.fromtimestamp(due):%d %b %H:%M:%S}  {job}  {ms:7.1f} ms  "
                   + ("shared" if shared else "alone ") + ("  (deploy)" if near else ""))
    calm = [r for r in rows if not r[4]]
    for label, some in (("the 20 latest", calm[:20]),
                        (f"the {sum(r[0] > 100 for r in calm)} over 100 ms", [r for r in calm if r[0] > 100]),
                        ("all", calm)):
        if some:
            n = sum(r[3] for r in some)
            out.append(f"of {label} with no deploy near, {n} of {len(some)} "
                       f"({100 * n / len(some):.0f} %) are in a shared second")
    return out


async def quiet(_err):
    pass


async def lateness(hours):
    since = time.time() - hours * 3600
    try:
        nc = await nats.connect(URL, user="app", password=os.environ["NATS_APP_PASSWORD"],
                                inbox_prefix="_INBOX_app", allow_reconnect=False, connect_timeout=5,
                                error_cb=quiet)
    except Exception as err:                       # the type only
        sys.exit(f"could not log in to {URL} as 'app' ({type(err).__name__})")
    try:
        msgs = await read_stream(nc.jetstream(), since, durable="lateness")
    finally:
        await nc.close()
    events = {p["id"]: p for subject, p, _ in msgs
              if subject in ("jobs.start.game.a", "jobs.start.game.b") and p["ts_us"] >= since * US}
    if not events:
        sys.exit("no A or B starts in that time")
    restarts = {p["agent_start_us"] for subject, p, _ in msgs if subject == "jobs.heartbeat"}
    first, last = min(p["ts_us"] for p in events.values()), max(p["ts_us"] for p in events.values())
    print(f"A and B stamps from {datetime.fromtimestamp(first // US)} to {datetime.fromtimestamp(last // US)}, "
          f"job-agent started {len(restarts)} time(s)\n")
    print("\n".join(report(delays([(p["job"], p["ts_us"]) for p in events.values()], restarts))))
    return 0


def main(argv):
    if argv[1:2] == ["starts"] and len(argv) in (4, 5):
        load_secrets()
        return asyncio.run(check_starts.main(argv[2:]))
    if argv[1:2] == ["lateness"] and len(argv) in (2, 3):
        load_secrets()
        return asyncio.run(lateness(float(argv[2]) if len(argv) == 3 else 24))
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
