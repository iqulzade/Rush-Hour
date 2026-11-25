#!/usr/bin/env python3
"""job-agent: send every job start on 10.13.2.4 to the JOBS stream on 10.13.2.3.

Runs as deploy's user unit job-agent.service and follows the systemd journal, which is
the buffer: nothing is lost while NATS or the agent is down.
  event      {id, job, kind, ts_us, host[, note]} on jobs.start.<kind>.<job>
  ts_us      when the start's message reached journald (_SOURCE_REALTIME_TIMESTAMP, set by
             the kernel); without that field, when journald wrote it
             (__REALTIME_TIMESTAMP). Never the send time
  id         the journal cursor, also sent as Nats-Msg-Id, so the stream drops repeats
  cursor     saved to ~/rush/state/cursor after each acknowledged publish; with none
             saved, the agent starts from local midnight
  heartbeat  every second on jobs.heartbeat, with the watermark: watermark_us is the ts_us
             of the newest A, B or C start sent, never the clock. Every game start up to
             it is in the stream, and it stands still if reading stops. Also counts the
             repeats the stream reported since the start
The 17 project jobs are the JOBS of shared/team5_model.py (a test checks the names).

Usage:
  python3 job_agent.py                       run (what job-agent.service does)
  python3 job_agent.py --scan FROM TO [KIND]
      print the starts in [FROM, TO) and send nothing. FROM and TO are Unix seconds or
      local times like 2026-11-23T17:00:00; KIND is game or project (default: both).
"""

import asyncio
import json
import logging
import os
import re
import signal
import socket
import sys
import threading
import time
from collections import Counter, namedtuple
from datetime import datetime
from pathlib import Path

log = logging.getLogger("job-agent")

STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"   # systemd's "Starting <unit>..." message

GAME_UNITS = {"game-a.service": "a", "game-b.service": "b", "game-c.service": "c"}

TIMER_JOBS = {   # Ubuntu's systemd timers in the model, started by PID 1
    "dpkg-db-backup.service": "dpkg-db-backup",
    "sysstat-collect.service": "sysstat-collect",
    "sysstat-rotate.service": "sysstat-rotate",
    "sysstat-summary.service": "sysstat-summary",
}

TEAM_JOBS = {   # /etc/cron.d/team5, each "root /usr/local/bin/team5-job <name>"
    "health-check", "db-backup", "db-maintenance", "offsite-sync",
    "cert-renew", "shift-report", "weekly-report", "five-hour-test",
}

UBUNTU_CRON = {   # exact commands of Ubuntu's cron lines in the model
    "cd / && run-parts --report /etc/cron.hourly": "cron-hourly",
    "test -x /usr/sbin/anacron || { cd / && run-parts --report /etc/cron.daily; }": "cron-daily",
    "test -x /usr/sbin/anacron || { cd / && run-parts --report /etc/cron.weekly; }": "cron-weekly",
    "test -e /run/systemd/system || SERVICE_MODE=1 /sbin/e2scrub_all -A -r": "e2scrub-reap",
    "test -e /run/systemd/system || SERVICE_MODE=1 /usr/libexec/e2fsprogs/e2scrub_all_cron":
        "e2scrub-weekly",
}

NOT_IN_MODEL = {   # cron lines that exist on the server but are not among the 17 jobs
    "test -x /usr/sbin/anacron || { cd / && run-parts --report /etc/cron.monthly; }",
}

# The journal's own filter, so the reader only sees entries that can be starts: the
# "Starting" messages of the game units and the 4 timers, and cron's lines. Groups are
# joined with OR; in a group, different fields with AND and values of a field with OR.
# match() still decides, using the trusted fields; a test checks that no real start
# is filtered out.
JOURNAL_MATCHES = (
    {"MESSAGE_ID": (STARTING,), "USER_UNIT": tuple(sorted(GAME_UNITS))},
    {"MESSAGE_ID": (STARTING,), "UNIT": tuple(sorted(TIMER_JOBS))},
    {"SYSLOG_IDENTIFIER": ("CRON",)},
)

CMD_RE = re.compile(r"^\((?P<user>[^)]*)\) CMD \((?P<cmd>.*)\)\s*$")   # as in team5-collect
TEAM_JOB_RE = re.compile(r"team5-job\s+(\S+)")                         # as in team5-collect

AFTER_BOOT_US = 10 * 60 * 1_000_000   # timer runs this soon after a boot: note "after boot"
LOOK_S = 0.03                         # the watcher thread looks at the journal this often
EARLIEST_US = 1_600_000_000 * 1_000_000   # 2020: anything older is a units mistake

Start = namedtuple("Start", "kind job ts_us written_us cursor note")


# ---- Which journal entries are job starts (pure functions, tested on Windows) ----------

def text(value):
    """A journal field as text. journalctl's JSON gives a list of byte values for text
    that is not UTF-8, python-systemd gives bytes; a field logged twice is a list."""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, list):
        if value and all(isinstance(x, int) for x in value):
            return bytes(value).decode("utf-8", "replace")
        return ""
    return "" if value is None else str(value)


def start(entry, kind, job, note=""):
    """journald stamps an entry when it gets to it, so while it is busy (its 5-minute sync,
    a rotation) the written time is late: up to 0.92 s on 24 Nov, with the starts on time.
    The source time is when the message reached journald's socket."""
    written = int(entry["__REALTIME_TIMESTAMP"])
    source = text(entry.get("_SOURCE_REALTIME_TIMESTAMP"))
    return Start(kind, job, int(source) if source.isdigit() else written, written,
                 text(entry["__CURSOR"]), note)


def match(entry, uid):
    """The job start this journal entry records.

    Returns (Start, None) for a start, (None, problem) for a root cron command that is
    not in the model, and (None, None) for everything else. Exactly one entry counts
    per start: systemd's "Starting ..." message (its "Finished ..." message carries
    JOB_TYPE=start too) or cron's "(root) CMD (...)" line. Who logged the entry is
    checked with fields the logging process cannot set itself (_PID, _UID, _SYSTEMD_*).
    """
    def get(key):
        return text(entry.get(key))

    if get("MESSAGE_ID") == STARTING:
        unit = get("USER_UNIT")
        if (unit in GAME_UNITS and get("_UID") == uid
                and get("_SYSTEMD_UNIT") == f"user@{uid}.service"
                and get("_SYSTEMD_USER_UNIT") == "init.scope"):
            return start(entry, "game", GAME_UNITS[unit]), None
        unit = get("UNIT")
        if unit in TIMER_JOBS and get("_PID") == "1" and get("_UID") == "0":
            after_boot = int(entry["__MONOTONIC_TIMESTAMP"]) < AFTER_BOOT_US
            return start(entry, "project", TIMER_JOBS[unit], "after boot" if after_boot else ""), None
        return None, None

    # Some cron entries lack _COMM and _SYSTEMD_UNIT (the process ended before journald
    # looked), so cron is recognized by its identifier and _UID only, as team5-collect does.
    if get("SYSLOG_IDENTIFIER") != "CRON" or get("_UID") != "0":
        return None, None
    m = CMD_RE.match(get("MESSAGE"))
    if not m or m.group("user") != "root":
        return None, None
    cmd = m.group("cmd")
    if cmd in UBUNTU_CRON:
        return start(entry, "project", UBUNTU_CRON[cmd]), None
    if cmd in NOT_IN_MODEL:
        return None, None
    team = TEAM_JOB_RE.search(cmd)
    if team and team.group(1) in TEAM_JOBS:
        return start(entry, "project", team.group(1)), None
    return None, f"root cron command not in the model, not sent: {cmd}"


def event(s, host):
    e = {"id": s.cursor, "job": s.job, "kind": s.kind, "ts_us": s.ts_us, "host": host}
    if s.note:
        e["note"] = s.note
    return e


def subject(s):
    return f"jobs.start.{s.kind}.{s.job}"


def sane(s, now_us):
    """A timestamp in seconds or from the future means a bug: refuse to send it."""
    return EARLIEST_US < s.ts_us <= now_us + 60 * 1_000_000


def now_us():
    return time.time_ns() // 1000


def local(ts_us):
    t = datetime.fromtimestamp(ts_us // 1_000_000)
    return t.replace(microsecond=ts_us % 1_000_000)


# ---- The journal (runs only on 10.13.2.4) ----------------------------------------------

def open_journal(matched=True):
    """python-systemd's Reader, with the fields kept raw like journalctl's JSON: text
    stays text and both timestamps stay integers in microseconds (the default
    converters turn them into datetime objects and UUIDs). With `matched`, it only
    returns entries JOURNAL_MATCHES lets through."""
    from systemd import journal
    raw = {
        "MESSAGE_ID": bytes.decode,
        "_PID": bytes.decode,
        "_UID": bytes.decode,
        "__REALTIME_TIMESTAMP": int,
        "_SOURCE_REALTIME_TIMESTAMP": int,
        "__MONOTONIC_TIMESTAMP": lambda m: int(m[0]),
    }
    reader = journal.Reader(converters=raw)
    if matched:
        for i, group in enumerate(JOURNAL_MATCHES):
            if i:
                reader.add_disjunction()
            reader.add_match(*(f"{field}={value}" for field, values in group.items() for value in values))
    return reader


def read_cursor(path):
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return ""


def save_cursor(path, cursor):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(cursor + "\n")
    os.replace(tmp, path)   # atomic: the file is always a whole cursor


def position(reader, cursor_file):
    """Put the reader just after the saved cursor, or at local midnight without one."""
    saved = read_cursor(cursor_file)
    if not saved:
        midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        reader.seek_realtime(midnight.timestamp())
        log.info("no saved cursor: starting from %s", midnight.isoformat())
        return
    reader.seek_cursor(saved)
    first = reader.get_next()
    if first and not reader.test_cursor(saved):
        reader.get_previous()   # the saved entry is gone from the journal: keep this one
        log.warning("saved cursor no longer in the journal: resuming at the next entry")
    else:
        log.info("resuming after the saved cursor")


# ---- Sending ----------------------------------------------------------------------------

class Agent:
    def __init__(self, js, reader, cursor_file, host, uid, open_watch=None):
        self.js, self.reader, self.cursor_file = js, reader, cursor_file
        self.host, self.uid = host, uid
        self.open_watch = open_watch or open_journal   # the watcher thread's own reader
        self.started_us = now_us()
        self.watermark_us = 0
        self.published = 0
        self.duplicates = 0
        self.counts = Counter()
        self.problems = set()
        self.stopping = asyncio.Event()

    async def publish(self, s):
        """Send one start and wait for the stream's ack, retrying the same start until
        it is acknowledged; only then save its cursor. False: stopped before the ack."""
        data = json.dumps(event(s, self.host), separators=(",", ":")).encode()
        wait = 1
        while True:
            try:
                ack = await self.js.publish(subject(s), data, timeout=5, stream="JOBS",
                                            headers={"Nats-Msg-Id": s.cursor})
                break
            except Exception as e:   # NATS down or slow: the journal keeps our place
                if self.stopping.is_set():
                    return False
                log.warning("publish failed (%s), retrying in %d s", type(e).__name__, wait)
                await asyncio.sleep(wait)
                wait = min(wait * 2, 30)
        if ack.duplicate:
            self.duplicates += 1
            log.warning("the stream already had %s %s at %s (duplicate %d)",
                        s.kind, s.job, local(s.ts_us), self.duplicates)
        self.published += 1
        self.counts[s.kind] += 1
        save_cursor(self.cursor_file, s.cursor)
        return True

    def next_entry(self):
        """The journal's next entry, or an empty one. process() comes first, each time: the
        reader goes by one numbering over all files it knows and skips what lies below its
        place in a file it learns of later. journald rotates one file at a time, so after a
        wait for NATS, reading on without looking passes deploy's new file with the system
        file's cron lines. On 25 Nov that lost 20,409 A, B and C starts."""
        self.reader.process()
        return self.reader.get_next()

    async def follow(self):
        """Send every start within about LOOK_S of its journal stamp, cheaply.

        journald's "journal changed" signal comes up to 0.5 s after a write (measured
        with pickup_probe.py, 23 Nov), so waiting for it, or for the journal's file
        descriptor, delays every start by about 0.4 s. A watcher thread with its own
        reader therefore looks every LOOK_S (reader.wait with that ceiling, so the
        signal also wakes it) and wakes this coroutine only when it finds a new entry.
        Waking the event loop for every look cost about 3 % CPU here; this way it wakes
        two or three times a second. This coroutine reads every new entry with its own
        reader (next_entry() until it is empty) and awaits each start's ack. The two
        readers are never shared between threads, and no journal call on the event loop
        waits. The flag is cleared before each pass, so a change during a send starts
        another.

        The watermark moves only when an A, B or C start is sent: they lie at most 4 s
        apart, in deploy's journal file. Other entries do not count, because journald
        rotates one file at a time, and cron's lines, in the system file, could still
        be read while the game's file is not. It is the start's ts_us, the time the
        counts use: one sender sends all game starts through one socket, so they are
        written in the order of their ts_us. The written time would not do: after a hang
        journald writes its whole queue as of now, and the first start would already
        pass Stop + 1 s with the others unsent."""
        loop = asyncio.get_running_loop()
        changed, stop_watch = asyncio.Event(), threading.Event()
        self.reader.fileno()               # sets up its change watch: without one, process()
                                           # does nothing and a rotation goes unnoticed
        watch_reader = self.open_watch()
        watch_reader.seek_tail()
        watch_reader.get_previous()        # the watcher only needs to see what comes next

        def watch():
            while not stop_watch.is_set():
                watch_reader.wait(LOOK_S)
                if watch_reader.get_next():
                    while watch_reader.get_next():
                        pass
                    try:
                        loop.call_soon_threadsafe(changed.set)
                    except RuntimeError:   # the event loop has closed: stop watching
                        return

        watcher = threading.Thread(target=watch, name="journal-watch", daemon=True)
        watcher.start()
        caught_up = False
        try:
            while not self.stopping.is_set():
                changed.clear()
                entry = self.next_entry()
                while entry:
                    s, problem = match(entry, self.uid)
                    if problem and problem not in self.problems:
                        self.problems.add(problem)
                        log.warning(problem)
                    if s:
                        if not sane(s, now_us()):
                            raise SystemExit(f"refusing a start with a bad timestamp: {s}")
                        if not await self.publish(s):
                            return
                        if s.kind == "game":
                            self.watermark_us = max(self.watermark_us, s.ts_us)
                    if self.stopping.is_set():
                        return
                    entry = self.next_entry()
                if not caught_up:
                    caught_up = True
                    log.info("caught up: sent %d game and %d project starts, %d duplicates",
                             self.counts["game"], self.counts["project"], self.duplicates)
                try:   # wake on a change, or after 1 s in case the watcher missed one
                    await asyncio.wait_for(changed.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
        finally:
            stop_watch.set()
            watcher.join(timeout=2 * LOOK_S + 1)   # ends within one look

    async def heartbeat(self):
        while not self.stopping.is_set():
            if self.watermark_us:
                beat = {"watermark_us": self.watermark_us, "host": self.host,
                        "published": self.published, "duplicates": self.duplicates,
                        "agent_start_us": self.started_us}
                try:
                    await self.js.publish("jobs.heartbeat", timeout=5, stream="JOBS",
                                          payload=json.dumps(beat, separators=(",", ":")).encode())
                except Exception as e:
                    log.warning("heartbeat not sent (%s)", type(e).__name__)
            try:
                await asyncio.wait_for(self.stopping.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass


async def run():
    import nats

    url, user, password = (os.environ.get(k, "") for k in ("NATS_URL", "NATS_USER", "NATS_PASSWORD"))
    if not (url and user and password):
        sys.exit("NATS_URL, NATS_USER and NATS_PASSWORD must be set (~/rush/state/nats.env)")

    async def on_error(e):
        log.warning("NATS error: %s", type(e).__name__)

    async def on_disconnect():
        log.warning("NATS disconnected")

    async def on_reconnect():
        log.info("NATS reconnected")

    while True:
        try:
            nc = await nats.connect(url, user=user, password=password, name="job-agent",
                                    inbox_prefix="_INBOX_agent", connect_timeout=5,
                                    allow_reconnect=True, max_reconnect_attempts=-1,
                                    reconnect_time_wait=2, error_cb=on_error,
                                    disconnected_cb=on_disconnect, reconnected_cb=on_reconnect)
            break
        except Exception as e:
            log.warning("cannot reach NATS at %s (%s), retrying in 5 s", url, type(e).__name__)
            await asyncio.sleep(5)
    log.info("connected to NATS at %s as %s", url, user)

    cursor_file = Path.home() / "rush" / "state" / "cursor"
    reader = open_journal()
    position(reader, cursor_file)
    agent = Agent(nc.jetstream(), reader, cursor_file, socket.gethostname(), str(os.getuid()))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, agent.stopping.set)   # finish the current send, then stop
    try:
        await asyncio.gather(agent.follow(), agent.heartbeat())
    finally:
        agent.stopping.set()
        await nc.drain()
        log.info("stopped: sent %d starts since %s, %d duplicates",
                 agent.published, local(agent.started_us), agent.duplicates)


# ---- --scan: what the journal holds, without sending ------------------------------------

def parse_time(value):
    """Unix seconds, or a local time like 2026-11-23T17:00:00."""
    try:
        return float(value)
    except ValueError:
        return datetime.fromisoformat(value).astimezone().timestamp()


def scan(frm, to, kind=None):
    reader = open_journal()
    reader.seek_realtime(frm)
    lo, hi = int(frm * 1_000_000), int(to * 1_000_000)
    uid = str(os.getuid())
    counts, problems = Counter(), Counter()
    for entry in reader:
        written = int(entry["__REALTIME_TIMESTAMP"])
        if written >= hi + 5_000_000:   # entries come in the order written, a little after their
            break                       # source time: read past TO
        s, problem = match(entry, uid)
        if problem and lo <= written < hi:
            problems[problem] += 1
        if s and lo <= s.ts_us < hi and kind in (None, s.kind):
            counts[(s.kind, s.job)] += 1
            print(f"{local(s.ts_us):%Y-%m-%d %H:%M:%S.%f}  {s.ts_us}  {s.kind:7}  {s.job}"
                  + (f"  ({s.note})" if s.note else ""))
    print(f"\n== starts in [{local(lo)}, {local(hi)}): {sum(counts.values())}")
    for (k, job), n in sorted(counts.items()):
        print(f"{n:7d}  {k:7}  {job}")
    for problem, n in sorted(problems.items()):
        print(f"{n:7d}  {problem}")


def main(argv):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s",
                        stream=sys.stdout if len(argv) == 1 else sys.stderr)
    if len(argv) == 1:
        asyncio.run(run())
    elif argv[1] == "--scan" and len(argv) in (4, 5) and (len(argv) == 4 or argv[4] in ("game", "project")):
        scan(parse_time(argv[2]), parse_time(argv[3]), argv[4] if len(argv) == 5 else None)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
