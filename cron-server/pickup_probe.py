#!/usr/bin/env python3
"""pickup_probe: how long a new journal entry takes to reach a reader, and what one look
at the journal costs. Read-only: it sends nothing and changes nothing.

    ~/rush/venv/bin/python ~/rush/pickup_probe.py [SECONDS]        (default 120, 10 to 600)
    ~/rush/venv/bin/python ~/rush/pickup_probe.py --costs
        times the publish/ack step (200 test publishes on jobs.probe.ack, with job-agent's
        NATS credentials, never printed) and the CPU of a 20 ms look loop, two ways
    ~/rush/venv/bin/python ~/rush/pickup_probe.py --sentinel
        30 s of the candidate design: a thread looks every 20 ms and wakes the event
        loop only when it finds a new entry; prints its CPU and the stamp -> read delay

Three readers follow the journal from its end at the same time for SECONDS:
  wait  sleeps in reader.wait(1.0) until journald says the journal changed (job-agent's
        first version)
  poll  the same call with a 10 ms ceiling, reader.wait(0.01): looks again every 10 ms
        whether or not that signal has come
  fd    event-driven, as job-agent's follow() now: the journal's descriptor on an asyncio
        loop, reader.process() in its callback, then get_next() until empty; with the
        journal matches (JOURNAL_MATCHES)
For each start (job_agent.match, so exactly the starts job-agent sends) it records when
each reader first read it and prints the delay from the journal stamp, per job. Then it
times single looks at the end of the journal (CPU per look), with and without matches.
"""

import asyncio
import glob
import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import job_agent  # noqa: E402  (open_journal, JOURNAL_MATCHES and match: the agent's rules)

US = 1_000_000
CEILING_S = {"wait": 1.0, "poll": 0.01}
MODES = ("wait", "poll", "fd")


def now_us():
    return time.time_ns() // 1000


def record(reader, seen, uid):
    """Read every new entry; note when each start is first read."""
    entry = reader.get_next()
    while entry:
        s, _ = job_agent.match(entry, uid)
        if s:
            seen.setdefault(s.cursor, (s.kind, s.job, s.written_us, now_us()))
        entry = reader.get_next()


def follow_waiting(mode, until_us, seen, wakes, gaps, uid):
    """The wait and poll readers: reader.wait() with a ceiling, all entries unmatched."""
    from systemd import journal
    reader = job_agent.open_journal(matched=False)
    reader.seek_tail()
    reader.get_previous()                 # stand on the last entry: only new ones follow
    last = now_us()
    while now_us() < until_us:
        change = reader.wait(CEILING_S[mode])
        woke = now_us()
        gaps.append(woke - last)
        last = woke
        if change != journal.NOP:
            wakes.append(woke)            # woken by journald's signal, not by the ceiling
        record(reader, seen, uid)


def follow_fd(until_us, seen, wakes, gaps, uid):
    """The fd reader: job-agent's event-driven loop, with the journal matches."""
    reader = job_agent.open_journal()
    reader.seek_tail()
    reader.get_previous()

    async def run():
        loop = asyncio.get_running_loop()
        changed = asyncio.Event()
        fd = reader.fileno()

        def on_journal_change():
            reader.process()
            wakes.append(now_us())
            changed.set()

        loop.add_reader(fd, on_journal_change)
        try:
            while now_us() < until_us:
                changed.clear()
                record(reader, seen, uid)
                try:
                    await asyncio.wait_for(changed.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
        finally:
            loop.remove_reader(fd)

    asyncio.run(run())


def look_cost(matched, part, looks=400):
    """CPU ms for one look at the end of the journal: process(), get_next(), or both."""
    reader = job_agent.open_journal(matched=matched)
    reader.seek_tail()
    reader.get_previous()
    reader.fileno()                      # set up the change watch, as the readers above do
    t0 = time.process_time()
    for _ in range(looks):
        if part in ("process", "both"):
            reader.process()
        if part in ("get_next", "both"):
            while reader.get_next():
                pass
    return (time.process_time() - t0) / looks * 1000


def loop_cpu(variant, seconds=30):
    """CPU share (%) of a 20 ms look loop on asyncio, run for `seconds`:
    executor  await run_in_executor(reader.wait, 0.02), as the 9 % version did
    loop      reader.process(), then await asyncio.sleep(0.02): no thread hop
    Both read every new entry with get_next() after each look."""
    reader = job_agent.open_journal()
    reader.seek_tail()
    reader.get_previous()
    reader.fileno()

    async def run():
        loop = asyncio.get_running_loop()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if variant == "executor":
                await loop.run_in_executor(None, reader.wait, 0.02)
            else:
                reader.process()
                await asyncio.sleep(0.02)
            while reader.get_next():
                pass

    cpu, wall = time.process_time(), time.monotonic()
    asyncio.run(run())
    return (time.process_time() - cpu) / (time.monotonic() - wall) * 100


def sentinel(seconds=30, every_s=0.02):
    """The candidate design, run for `seconds`: a thread with its own reader looks every
    20 ms (reader.wait with that ceiling, so journald's signal also wakes it) and wakes
    the asyncio loop only when it finds a new entry; the loop then drains its own reader,
    as follow() does. Returns (CPU % of one core, delays in us from stamp to the read)."""
    look = job_agent.open_journal()      # the thread's reader
    main = job_agent.open_journal()      # the loop's reader
    for reader in (look, main):
        reader.seek_tail()
        reader.get_previous()
    uid, delays = str(os.getuid()), []

    async def run():
        loop = asyncio.get_running_loop()
        changed, stop = asyncio.Event(), threading.Event()

        def watch():
            while not stop.is_set():
                look.wait(every_s)
                if look.get_next():
                    while look.get_next():
                        pass
                    loop.call_soon_threadsafe(changed.set)

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                changed.clear()
                main.process()
                entry = main.get_next()
                while entry:
                    s, _ = job_agent.match(entry, uid)
                    if s:
                        delays.append(now_us() - s.written_us)
                    entry = main.get_next()
                try:
                    await asyncio.wait_for(changed.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
        finally:
            stop.set()
            thread.join(2)

    cpu, wall = time.process_time(), time.monotonic()
    asyncio.run(run())
    return (time.process_time() - cpu) / (time.monotonic() - wall) * 100, delays


def nats_env():
    """job-agent's NATS settings from ~/rush/state/nats.env; never printed."""
    env = {}
    for line in (Path.home() / "rush" / "state" / "nats.env").read_text().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return env


async def ack_times(n=200, gap_s=0.1):
    """Round trips in us, as job-agent: n JetStream publishes on jobs.probe.ack (a subject
    the app and check_starts ignore), each timed from publish to the stream's ack; and n
    plain NATS round trips (flush: PING/PONG), which store nothing."""
    import nats
    env = nats_env()

    async def quiet(_err):
        pass

    nc = await nats.connect(env["NATS_URL"], user=env["NATS_USER"], password=env["NATS_PASSWORD"],
                            name="pickup-probe", inbox_prefix="_INBOX_agent", connect_timeout=5,
                            allow_reconnect=False, error_cb=quiet)
    js = nc.jetstream()
    acks, pings = [], []
    try:
        for i in range(n):
            t = time.perf_counter_ns()
            await nc.flush(timeout=5)
            pings.append((time.perf_counter_ns() - t) // 1000)
            data = json.dumps({"probe": i, "sent_us": now_us()}, separators=(",", ":")).encode()
            t = time.perf_counter_ns()
            await js.publish("jobs.probe.ack", data, timeout=5, stream="JOBS",
                             headers={"Nats-Msg-Id": f"probe-{os.getpid()}-{i}"})
            acks.append((time.perf_counter_ns() - t) // 1000)
            await asyncio.sleep(gap_s)
    finally:
        await nc.close()
    return acks, pings


def costs():
    """pickup_probe.py --costs: the publish/ack step and the CPU of a 20 ms look loop."""
    acks, pings = asyncio.run(ack_times())
    print("publish to the JOBS stream and wait for its ack (200, one every 0.1 s):")
    print(f"  JetStream publish -> ack        {stats(acks)}")
    print(f"  plain NATS round trip (PING)    {stats(pings)}")
    print("CPU of a 20 ms look loop (30 s each):")
    for variant in ("executor", "loop"):
        print(f"  {variant:8} {loop_cpu(variant):5.2f} % of one core")


def stats(values):
    v = sorted(values)
    if not v:
        return "n=  0"
    n = len(v)
    return (f"n={n:3}  median {v[n // 2] / 1000:6.1f}  p99 {v[int(0.99 * (n - 1))] / 1000:6.1f}"
            f"  max {v[-1] / 1000:6.1f} ms")


def main(argv):
    if argv[1:] == ["--costs"]:
        return costs()
    if argv[1:] == ["--sentinel"]:
        cpu, delays = sentinel()
        print(f"sentinel thread, 20 ms looks (30 s): {cpu:.2f} % of one core; "
              f"stamp -> read {stats(delays)}")
        return None
    seconds = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 120
    if not 10 <= seconds <= 600:
        sys.exit("choose 10 to 600 seconds")
    version = subprocess.run(["systemctl", "--version"], capture_output=True, text=True).stdout
    files = glob.glob("/var/log/journal/*/*.journal") + glob.glob("/run/log/journal/*/*.journal")
    print(f"pickup_probe: {seconds} s on {os.uname().nodename}, {version.splitlines()[0]}, "
          f"{len(files)} journal files", flush=True)
    uid = str(os.getuid())
    until = now_us() + seconds * US
    seen = {mode: {} for mode in MODES}
    wakes = {mode: [] for mode in MODES}
    gaps = {mode: [] for mode in MODES}
    threads = [threading.Thread(target=follow_waiting, args=(m, until, seen[m], wakes[m], gaps[m], uid))
               for m in CEILING_S]
    threads.append(threading.Thread(target=follow_fd, args=(until, seen["fd"], wakes["fd"], gaps["fd"], uid)))
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    common = seen["wait"].keys() & seen["poll"].keys() & seen["fd"].keys()
    print("starts read: " + ", ".join(f"{m} {len(seen[m])}" for m in MODES) + f", by all three {len(common)}")
    print("delay from the journal stamp to the first read:")
    jobs = sorted({(k, j) for d in seen.values() for k, j, _, _ in d.values()})
    for kind, job in jobs + [("all", "game starts")]:
        cells = []
        for mode in MODES:
            delays = [t - ts for k, j, ts, t in seen[mode].values()
                      if (k, j) == (kind, job) or (kind == "all" and k == "game")]
            cells.append(f"{mode} {stats(delays)}")
        print(f"  {kind:7} {job:15} " + "  |  ".join(cells))
    for mode in ("wait", "fd"):
        bins = Counter((w % US) // 50_000 for w in wakes[mode])
        print(f"the {mode} reader was woken by the journal's signal at these points of each second:")
        for b in sorted(bins):
            print(f"  {b * 50:3}-{b * 50 + 49:3} ms  {'#' * min(bins[b], 60)} {bins[b]}")
    print(f"poll loop: longest gap between looks {max(gaps['poll'], default=0) / 1000:.1f} ms "
          f"(near 1000 ms would mean the readers blocked each other)")
    print("CPU per look at the end of the journal (400 looks each):")
    for matched in (False, True):
        for part in ("process", "get_next", "both"):
            label = f"{'with' if matched else 'without'} matches, {part}()"
            print(f"  {label:34} {look_cost(matched, part):.3f} ms")


if __name__ == "__main__":
    main(sys.argv)
