"""Check that every job start in a time window reached the JOBS stream exactly once.

Run by a human, because it needs the app password, from the repo root:
    web-server\\.venv\\Scripts\\python web-server\\nats\\check_starts.py FROM TO [SCAN_FILE]
FROM, TO   the window [FROM, TO): Unix seconds, or local times like 2026-11-23T18:00:00.
           TO must be at least 20 s ago: the C check also reads the 10 s after it.
SCAN_FILE  the output of  job_agent.py --scan FROM TO  on 10.13.2.4: the journal's starts

It reads the stream as the app user and prints PASS/FAIL lines:
  - no event id is in the stream twice
  - the stream holds exactly the journal's starts, no more and no fewer (with SCAN_FILE)
  - A started in every second s = 2 (mod 4) of the window and B in every s = 0 (mod 6),
    once each; C ran once in every 10-second slot inside the window
  - the heartbeat paused only while the agent was stopped, and every agent run
    reported 0 duplicates (resends the stream dropped)
It also shows how long after their exact second A and B were stamped. It never prints
the password. Exit code 0 means every check passed.

The journal stamps a start about 9 ms after its timer fires, so a C run that fires in the
last milliseconds of its slot is stamped in the next slot. The C check counts such a run
for its own slot and lists it. Only this check does that: the game counts every start in
the second its stamp falls in.
"""

import asyncio
import getpass
import json
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median

import nats
from nats.errors import TimeoutError as NatsTimeout
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy
from nats.js.errors import NotFoundError

URL = os.environ.get("NATS_URL", "nats://10.13.2.3:4222")
DURABLE = "checkstarts"
US = 1_000_000
SLOT_US = 10 * US    # C runs once in every slot [10k, 10k + 10) s
LATE_US = US         # the most a stamp may trail its timer: A and B must stay in their second
failures = 0


def report(ok, text):
    global failures
    print(("PASS  " if ok else "FAIL  ") + text)
    if not ok:
        failures += 1


def parse_time(value):
    try:
        return int(float(value))
    except ValueError:
        return int(datetime.fromisoformat(value).astimezone().timestamp())


def clock(seconds):
    return datetime.fromtimestamp(seconds).strftime("%H:%M:%S")


def stamp(ts_us):
    """A journal stamp as local time, to the microsecond."""
    t = datetime.fromtimestamp(ts_us // US) + timedelta(microseconds=ts_us % US)
    return t.strftime("%H:%M:%S.%f")


def stamp_delay_us(job, ts_us):
    """How long after its scheduled second an A or B start was stamped.

    A is due at s = 2 (mod 4) and B at s = 0 (mod 6), so a stamp 1 s or more late, which
    lands in the wrong second, still gets its full delay.
    """
    s = ts_us // US
    back = (s - 2) % 4 if job == "a" else s % 6
    return back * US + ts_us % US


def c_runs_per_slot(c_ts_us, lo, hi):
    """Check that C ran once in each 10-second slot inside the window [lo, hi).

    c_ts_us: the stamps of the C starts from lo - 10 to hi + 10 (s). A run that fires in
    the last ms of its slot is stamped in the next one, which then holds two starts while
    its own slot holds none. If the earlier of the two is stamped less than LATE_US after
    the boundary, it is counted for the empty slot.
    Returns (number of slots checked, first second of each slot without exactly one run,
    [(stamp, ms after the boundary)] for each run counted for the slot before).
    """
    per_slot = defaultdict(list)
    for t in c_ts_us:
        per_slot[t // SLOT_US].append(t)
    first, last = -(-lo // 10), hi // 10            # the slots inside: first .. last - 1
    runs = {k: len(per_slot[k]) for k in range(first - 1, last + 1)}
    late = []
    for k in range(first - 1, last):
        boundary = (k + 1) * SLOT_US
        if runs[k] == 0 and runs[k + 1] == 2 and min(per_slot[k + 1]) - boundary < LATE_US:
            runs[k] = runs[k + 1] = 1
            t = min(per_slot[k + 1])
            late.append((t, (t - boundary) / 1000))
    bad = [k * 10 for k in range(first, last) if runs[k] != 1]
    return max(0, last - first), bad, late


def stored_at(msg):
    t = msg.metadata.timestamp
    return t.timestamp() if hasattr(t, "timestamp") else t / 1e9


def load_scan(path):
    """(kind, job, ts_us) of every start in a job_agent.py --scan listing."""
    starts = Counter()
    for line in open(path, encoding="utf-8-sig"):
        p = line.split()
        if len(p) >= 5 and p[2].isdigit():
            starts[(p[3], p[4], int(p[2]))] += 1
    return starts


async def read_stream(js, since, durable=DURABLE):
    """Every message stored in JOBS since `since` (Unix seconds), up to the last one now.
    Each tool passes its own durable name, so two tools never share a consumer."""
    last = (await js.stream_info("JOBS")).state.last_seq
    try:
        await js.delete_consumer("JOBS", durable)   # left over from an interrupted run
    except NotFoundError:
        pass
    start = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    config = ConsumerConfig(durable_name=durable, ack_policy=AckPolicy.EXPLICIT,
                            deliver_policy=DeliverPolicy.BY_START_TIME, opt_start_time=start)
    sub = await js.pull_subscribe("jobs.>", durable=durable, stream="JOBS", config=config,
                                  inbox_prefix=b"_INBOX_app.")
    out, done = [], False
    try:
        while not done:
            try:
                batch = await sub.fetch(500, timeout=3)
            except NatsTimeout:
                break
            for m in batch:
                out.append((m.subject, json.loads(m.data), stored_at(m)))
                await m.ack()
                done = done or m.metadata.sequence.stream >= last
    finally:
        await sub.unsubscribe()
        await js.delete_consumer("JOBS", durable)
    return out


def show(label, seconds, limit=5):
    for s in seconds[:limit]:
        print(f"      {label} {clock(s)}")
    if len(seconds) > limit:
        print(f"      ... and {len(seconds) - limit} more")


async def main(args):
    if len(args) not in (2, 3):
        sys.exit(__doc__)
    lo, hi = parse_time(args[0]), parse_time(args[1])
    if hi > time.time() - 20:
        sys.exit("TO must be at least 20 s ago: the C check also reads the 10 s after it.")
    journal = load_scan(args[2]) if len(args) == 3 else None
    pw = os.environ.get("NATS_APP_PASSWORD") or getpass.getpass("NATS password for 'app': ")
    try:
        nc = await nats.connect(URL, user="app", password=pw, inbox_prefix="_INBOX_app",
                                allow_reconnect=False, connect_timeout=5)
    except Exception as e:
        sys.exit(f"Could not log in to {URL} as 'app' (wrong password?): {e}")
    msgs = await read_stream(nc.jetstream(), lo - 10)
    await nc.close()

    print(f"window {datetime.fromtimestamp(lo)} to {datetime.fromtimestamp(hi)} "
          f"(Unix {lo} to {hi}), {len(msgs)} messages read\n")
    starts = [(s, p) for s, p, _ in msgs
              if s.startswith("jobs.start.") and lo * US <= p["ts_us"] < hi * US]
    beats = sorted((t, p) for s, p, t in msgs if s == "jobs.heartbeat" and lo <= t < hi)

    # 1. Exactly once in the stream
    ids = Counter(p["id"] for _, p in starts)
    report(all(n == 1 for n in ids.values()),
           f"{len(starts)} starts in the window, no event id twice")
    report(all(s == f"jobs.start.{p['kind']}.{p['job']}" for s, p in starts),
           "every subject matches its event")

    # 2. The stream holds exactly the journal's starts
    stream = Counter((p["kind"], p["job"], p["ts_us"]) for _, p in starts)
    if journal is not None:
        missing, extra = journal - stream, stream - journal
        report(not missing and not extra,
               f"the stream holds exactly the journal's {sum(journal.values())} starts")
        for (kind, job, ts), n in sorted(missing.items(), key=lambda x: x[0][2])[:10]:
            print(f"      missing from the stream: {kind} {job} {clock(ts // US)}")
        for (kind, job, ts), n in sorted(extra.items(), key=lambda x: x[0][2])[:10]:
            print(f"      in the stream, not in the journal: {kind} {job} {clock(ts // US)}")

    # 3. The game jobs follow their schedules
    game = defaultdict(Counter)
    for _, p in starts:
        if p["kind"] == "game":
            game[p["job"]][p["ts_us"] // US] += 1
    for job, r, m in (("a", 2, 4), ("b", 0, 6)):
        want = {s for s in range(lo, hi) if s % m == r}
        got = game[job]
        missing = sorted(want - set(got))
        extra = sorted(set(got) - want)
        twice = sorted(s for s, n in got.items() if n > 1)
        report(not (missing or extra or twice),
               f"{job.upper()} started in all {len(want)} seconds s = {r} (mod {m}), once each")
        show("missing", missing)
        show("extra", extra)
        show("twice", twice)
    ab = sorted((stamp_delay_us(p["job"], p["ts_us"]), p["job"], p["ts_us"])
                for _, p in starts if p["kind"] == "game" and p["job"] in ("a", "b"))
    if ab:
        slowest, job, t = ab[-1]
        print(f"      A and B stamped after their exact second: median "
              f"{median(d for d, _, _ in ab) / 1000:.1f} ms, 99% within "
              f"{ab[int(0.99 * (len(ab) - 1))][0] / 1000:.1f} ms, slowest "
              f"{slowest / 1000:.1f} ms ({job.upper()} at {clock((t - slowest) // US)})")
    c_ts = {p["id"]: p["ts_us"] for s, p, _ in msgs
            if s == "jobs.start.game.c" and (lo - 10) * US <= p["ts_us"] < (hi + 10) * US}
    slots, bad, late = c_runs_per_slot(c_ts.values(), lo, hi)
    report(not bad, f"C ran once in each of the {slots} 10-second slots inside the window"
           + (f" ({len(late)} stamped just after their slot ended)" if late else ""))
    show("slot without exactly one C run:", bad)
    for t, ms in late:
        print(f"      the {clock(t // SLOT_US * 10 - 10)} slot's run was stamped {ms:.1f} ms "
              f"after the slot ended ({stamp(t)})")

    project = Counter(p["job"] for _, p in starts if p["kind"] == "project")
    print("      project starts: "
          + (", ".join(f"{j} {n}" for j, n in sorted(project.items())) or "none"))

    # 4. Heartbeats: pauses, duplicates per agent run, watermark
    if not beats:
        print("      no heartbeats stored in this window: the agent was not running then "
              "(a window sent later as a backfill has none)")
        print()
        print("All checks passed." if failures == 0 else f"{failures} check(s) FAILED.")
        return 1 if failures else 0
    for (a, _), (b, _) in zip(beats, beats[1:]):
        if b - a > 2.5:
            print(f"      heartbeat paused {clock(a)} -> {clock(b)} ({b - a:.1f} s)")
    runs = defaultdict(int)
    for _, p in beats:
        runs[p["agent_start_us"]] = max(runs[p["agent_start_us"]], p["duplicates"])
    report(all(d == 0 for d in runs.values()),
           f"{len(runs)} agent runs sent heartbeats in the window; duplicates reported: "
           + ", ".join(f"{d} (run started {clock(s // US)})" for s, d in sorted(runs.items())))
    lag = max(t - p["watermark_us"] / US for t, p in beats)
    report(lag < 5, f"watermark never more than 5 s behind (at most {lag:.1f} s)")

    print()
    print("All checks passed." if failures == 0 else f"{failures} check(s) FAILED.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
