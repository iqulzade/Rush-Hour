"""job_agent.match() on real journal entries from 10.13.2.4 and on variations of them.

journal_samples.jsonl holds 11 entries recorded by cron-server/inspect-journal.sh on
23 Nov 2026: two game-a starts, one sysstat-collect run and three cron lines.
"""

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest
from conftest import US, FakeClock, heartbeat_msg

import job_agent as ja
import team5_model

UID = "1001"   # deploy on 10.13.2.4
SAMPLES = [json.loads(line) for line in
           (Path(__file__).with_name("journal_samples.jsonl")).read_text().splitlines()]
GAME_START, GAME_FINISHED, _, _, SYS_FINISHED_OLD, SYS_START, SYS_DEACTIVATED, \
    SYS_FINISHED, CRON_HOURLY, CRON_HEALTH, CRON_HEALTH_SH = SAMPLES


def starts(entries):
    return [s for s in (ja.match(e, UID)[0] for e in entries) if s]


def cron(command, user="root", **changes):
    """A real cron entry with another command (the one without _COMM/_SYSTEMD_UNIT)."""
    return {**CRON_HOURLY, "MESSAGE": f"({user}) CMD ({command})", **changes}


# ---- Real entries -----------------------------------------------------------------------

def test_real_entries_give_one_start_each():
    got = [(s.kind, s.job, s.ts_us, s.note) for s in starts(SAMPLES)]
    assert got == [
        ("game", "a", 1795440434008835, ""),
        ("game", "a", 1795440438009828, ""),
        ("project", "sysstat-collect", 1795440000056790, ""),
        ("project", "cron-hourly", 1795439821151910, ""),
        ("project", "health-check", 1795440001148477, ""),
        ("project", "health-check", 1795440301352702, ""),
    ]


def test_finished_and_deactivated_messages_are_not_starts():
    # "Finished ..." carries JOB_TYPE=start as well; counting it would double every count
    for e in (GAME_FINISHED, SYS_FINISHED_OLD, SYS_DEACTIVATED, SYS_FINISHED):
        assert e.get("JOB_TYPE") in ("start", None)
        assert ja.match(e, UID) == (None, None)


def test_id_is_the_cursor_and_time_is_the_journal_stamp():
    s = ja.match(GAME_START, UID)[0]
    assert s.cursor == GAME_START["__CURSOR"]
    assert s.ts_us == int(GAME_START["__REALTIME_TIMESTAMP"])   # not _SOURCE_REALTIME_TIMESTAMP


def test_cron_entry_without_process_fields_still_counts():
    assert "_COMM" not in CRON_HOURLY and "_SYSTEMD_UNIT" not in CRON_HOURLY
    assert ja.match(CRON_HOURLY, UID)[0].job == "cron-hourly"
    assert ja.match(CRON_HEALTH_SH, UID)[0].job == "health-check"   # logged by sh, not cron


# ---- The 17 jobs and their names --------------------------------------------------------

def test_the_17_names_are_the_models_jobs():
    team, ubuntu, timers = ja.TEAM_JOBS, set(ja.UBUNTU_CRON.values()), set(ja.TIMER_JOBS.values())
    assert (len(team), len(ubuntu), len(timers)) == (8, 5, 4)
    assert not (team & ubuntu or team & timers or ubuntu & timers)
    assert team | ubuntu | timers == set(team5_model.JOBS)


@pytest.mark.parametrize("command,job", list(ja.UBUNTU_CRON.items()))
def test_ubuntu_cron_lines_get_the_models_names(command, job):
    assert ja.match(cron(command), UID)[0].job == job


@pytest.mark.parametrize("job", sorted(ja.TEAM_JOBS))
def test_team_jobs(job):
    s = ja.match(cron(f"/usr/local/bin/team5-job {job}"), UID)[0]
    assert (s.kind, s.job, s.note) == ("project", job, "")


@pytest.mark.parametrize("unit,job", list(ja.TIMER_JOBS.items()))
def test_timer_jobs(unit, job):
    assert ja.match({**SYS_START, "UNIT": unit}, UID)[0].job == job


@pytest.mark.parametrize("unit,job", list(ja.GAME_UNITS.items()))
def test_game_jobs(unit, job):
    s = ja.match({**GAME_START, "USER_UNIT": unit}, UID)[0]
    assert (s.kind, s.job, ja.subject(s)) == ("game", job, f"jobs.start.game.{job}")


# ---- Not in the model, unknown, or forged -----------------------------------------------

def test_monthly_line_is_ignored_quietly():
    command = "test -x /usr/sbin/anacron || { cd / && run-parts --report /etc/cron.monthly; }"
    assert ja.match(cron(command), UID) == (None, None)


@pytest.mark.parametrize("command", [
    "/usr/local/bin/team5-job new-job",            # a team job the model does not have
    "/usr/local/bin/something-else --flag",        # a root cron line nobody told us about
    "cd / && run-parts --report /etc/cron.hourly2",
])
def test_unknown_root_cron_lines_are_reported_not_sent(command):
    s, problem = ja.match(cron(command), UID)
    assert s is None and command in problem


@pytest.mark.parametrize("entry", [
    {**GAME_START, "_UID": "1000"},                          # another user's process
    {**GAME_START, "_SYSTEMD_UNIT": "cron.service"},         # not deploy's systemd
    {**GAME_START, "_SYSTEMD_USER_UNIT": "game-b.service"},  # a process inside a unit
    {**SYS_START, "_PID": "4242"},                           # not PID 1
    {**SYS_START, "_UID": "1001"},
    cron("/usr/local/bin/team5-job health-check", _UID="1001"),   # logger -t CRON by a user
    cron("/usr/local/bin/team5-job health-check", user="deploy"),
    {**CRON_HEALTH, "SYSLOG_IDENTIFIER": "cron"},
])
def test_forged_or_foreign_entries_are_ignored(entry):
    assert ja.match(entry, UID) == (None, None)


@pytest.mark.parametrize("entry", [
    {**SYS_START, "UNIT": "e2scrub_reap.service"},   # runs at boot; not the model's e2scrub-reap
    {**SYS_START, "UNIT": "fwupd-refresh.service"},  # Ubuntu timer outside the model
    {**SYS_START, "UNIT": "game-a.service"},         # A is a user unit, never a system one
    {**GAME_START, "USER_UNIT": "job-agent.service"},
])
def test_other_units_are_ignored(entry):
    assert ja.match(entry, UID) == (None, None)


# ---- "after boot" -----------------------------------------------------------------------

@pytest.mark.parametrize("since_boot_s,note", [(5, "after boot"), (599, "after boot"),
                                                (600, ""), (30171, "")])
def test_timer_runs_soon_after_boot_are_marked(since_boot_s, note):
    entry = {**SYS_START, "__MONOTONIC_TIMESTAMP": str(since_boot_s * 1_000_000)}
    assert ja.match(entry, UID)[0].note == note


def test_only_timer_runs_get_the_mark():
    soon = {"__MONOTONIC_TIMESTAMP": "5000000"}
    assert ja.match({**GAME_START, **soon}, UID)[0].note == ""
    assert ja.match({**CRON_HEALTH, **soon}, UID)[0].note == ""


# ---- The event ---------------------------------------------------------------------------

def test_event_fields():
    s = ja.match(CRON_HEALTH, UID)[0]
    assert ja.event(s, "ubuntu-server") == {
        "id": CRON_HEALTH["__CURSOR"], "job": "health-check", "kind": "project",
        "ts_us": 1795440001148477, "host": "ubuntu-server"}
    assert ja.subject(s) == "jobs.start.project.health-check"
    boot = ja.match({**SYS_START, "__MONOTONIC_TIMESTAMP": "5000000"}, UID)[0]
    assert ja.event(boot, "h")["note"] == "after boot"


def test_subjects_are_plain_nats_tokens():
    jobs = set(team5_model.JOBS) | set(ja.GAME_UNITS.values())
    for job in jobs:
        assert job and all(c.isalnum() or c == "-" for c in job), job


def test_timestamps_in_seconds_or_from_the_future_are_refused():
    s = ja.match(GAME_START, UID)[0]
    now = s.ts_us + 1_000_000
    assert ja.sane(s, now)
    assert not ja.sane(s._replace(ts_us=s.ts_us // 1_000_000), now)        # seconds, not us
    assert not ja.sane(s._replace(ts_us=now + 120 * 1_000_000), now)


def test_text_of_odd_fields():
    assert ja.text([104, 105]) == "hi"          # journalctl JSON: bytes as a list
    assert ja.text(b"hi") == "hi"               # python-systemd: bytes
    assert ja.text(["a", "b"]) == ""            # a field logged twice
    assert ja.text(None) == ""


# ---- the journal filter and the event-driven loop -----------------------------------------

def passes_journal_matches(entry):
    """JOURNAL_MATCHES as the journal applies them: any group; in it, every field; any value."""
    return any(all(ja.text(entry.get(field)) in values for field, values in group.items())
               for group in ja.JOURNAL_MATCHES)


def test_the_journal_filter_keeps_every_real_start_and_drops_the_rest():
    starts = [e for e in SAMPLES if ja.match(e, UID)[0]]
    others = [e for e in SAMPLES if not ja.match(e, UID)[0]]
    assert len(starts) == 6 and all(passes_journal_matches(e) for e in starts)
    assert len(others) == 5 and not any(passes_journal_matches(e) for e in others)


class FakeJournal:
    """Journal files shared by several readers, each with its own positions. rotate()
    starts a new file, as journald does."""

    def __init__(self):
        self.files = [[]]

    def append(self, *entries):
        self.files[-1].extend(entries)

    def rotate(self):
        self.files.append([])

    def reader(self):
        return FakeReader(self)


class FakeReader:
    """A reader whose wait() only sleeps: journald's change signal never comes, so new
    entries are found only by looking. As in systemd, process() does nothing until
    fileno() or wait() has set up the change watch, and a file that is new since then is
    read only after a process() that has a watch."""

    def __init__(self, journal):
        self.journal, self.watching, self.processed = journal, False, 0
        self.pos = [0] * len(journal.files)     # a position in each file it knows

    def seek_tail(self):
        self.pos = [len(self.journal.files[i]) for i in range(len(self.pos))]

    def get_previous(self):
        return {}

    def fileno(self):
        self.watching = True
        return -1

    def wait(self, timeout):
        self.watching = True
        time.sleep(timeout)
        self.process()

    def process(self):
        self.processed += 1
        if self.watching:
            self.pos += [0] * (len(self.journal.files) - len(self.pos))

    def get_next(self):
        for i, pos in enumerate(self.pos):
            if pos < len(self.journal.files[i]):
                self.pos[i] += 1
                return self.journal.files[i][pos]
        return {}


class FakeStream:
    def __init__(self):
        self.sent = []

    async def publish(self, subject, payload=b"", timeout=None, stream=None, headers=None):
        self.sent.append((subject, time.monotonic()))
        return type("Ack", (), {"duplicate": False})()


def test_follow_reads_new_starts_within_one_look_without_journalds_signal(tmp_path):
    game = [e for e in SAMPLES if ja.match(e, UID)[0] and ja.match(e, UID)[0].kind == "game"]
    journal, js = FakeJournal(), FakeStream()
    main = journal.reader()
    agent = ja.Agent(js, main, tmp_path / "cursor", "ubuntu-server", UID, open_watch=journal.reader)

    async def scenario():
        task = asyncio.create_task(agent.follow())
        await asyncio.sleep(0.1)                # caught up; the watcher thread is looking
        added = time.monotonic()
        journal.append(*game)

        async def all_sent():
            while len(js.sent) < len(game):
                await asyncio.sleep(0.001)
        await asyncio.wait_for(all_sent(), 1)
        latency = js.sent[-1][1] - added
        agent.stopping.set()
        journal.append({"MESSAGE": "not a start"})   # the watcher sees it and wakes follow()
        await asyncio.wait_for(task, 3)
        return latency

    latency = asyncio.run(scenario())
    assert [subject for subject, _ in js.sent] == ["jobs.start.game.a"] * len(game)
    assert latency < ja.LOOK_S + 0.05           # within one look, not journald's 0.4 s
    assert main.processed >= 1 and agent.watermark_us > 0
    assert (tmp_path / "cursor").read_text().strip() == game[-1]["__CURSOR"]
    assert not any(t.name == "journal-watch" and t.is_alive() for t in threading.enumerate())


def test_follow_keeps_reading_after_a_journal_rotation(tmp_path):
    game = [e for e in SAMPLES if ja.match(e, UID)[0] and ja.match(e, UID)[0].kind == "game"]
    journal, js = FakeJournal(), FakeStream()
    agent = ja.Agent(js, journal.reader(), tmp_path / "cursor", "ubuntu-server", UID,
                     open_watch=journal.reader)

    async def scenario():
        task = asyncio.create_task(agent.follow())
        await asyncio.sleep(0.1)
        journal.rotate()                        # journald starts a new file ...
        journal.append(*game)                   # ... and the next starts go into it

        async def all_sent():
            while len(js.sent) < len(game):
                await asyncio.sleep(0.001)
        try:
            await asyncio.wait_for(all_sent(), 2)
        finally:
            agent.stopping.set()
            await asyncio.wait_for(task, 3)

    asyncio.run(scenario())
    assert [subject for subject, _ in js.sent] == ["jobs.start.game.a"] * len(game)


# ---- the watermark: the newest A, B or C start sent, never the clock ----------------------

def game_start(job, ts_us):
    """A real game start, as job `job`, with another journal stamp and cursor."""
    return {**GAME_START, "USER_UNIT": f"game-{job}.service", "__REALTIME_TIMESTAMP": str(ts_us),
            "__CURSOR": f"cursor-{job}-{ts_us}"}


def cron_start(ts_us):
    return {**CRON_HEALTH, "__REALTIME_TIMESTAMP": str(ts_us), "__CURSOR": f"cursor-cron-{ts_us}"}


def follow_while(agent, script):
    """Run agent.follow() while the coroutine function `script` runs, then stop it."""
    async def scenario():
        task = asyncio.create_task(agent.follow())
        try:
            return await script()
        finally:
            agent.stopping.set()
            await asyncio.wait_for(task, 3)
    return asyncio.run(scenario())


async def until_sent(js, n):
    async def wait():
        while len(js.sent) < n:
            await asyncio.sleep(0.001)
    await asyncio.wait_for(wait(), 3)


def test_the_watermark_is_the_newest_game_start_sent_not_the_clock(tmp_path):
    journal, js, t = FakeJournal(), FakeStream(), 1795440438009828
    agent = ja.Agent(js, journal.reader(), tmp_path / "cursor", "ubuntu-server", UID,
                     open_watch=journal.reader)

    async def script():
        seen = []
        await asyncio.sleep(0.1)
        seen.append(agent.watermark_us)              # nothing read yet: no watermark, no heartbeat
        journal.append(game_start("a", t))
        await until_sent(js, 1)
        await asyncio.sleep(1.3)                     # longer than the loop's own 1 s wake
        seen.append(agent.watermark_us)              # ... and it has not moved
        journal.append(cron_start(t + 3_000_000))
        await until_sent(js, 2)
        await asyncio.sleep(0.05)
        seen.append(agent.watermark_us)              # cron lines are in another file: they do not move it
        for job, later in (("b", 4_000_000), ("c", 5_000_000)):
            journal.append(game_start(job, t + later))
            await until_sent(js, len(js.sent) + 1)
            await asyncio.sleep(0.05)
            seen.append(agent.watermark_us)
        return seen

    assert follow_while(agent, script) == [0, t, t, t + 4_000_000, t + 5_000_000]


class BlindReader(FakeReader):
    """A reader that misses a rotation, like job-agent's in b8baa79."""

    def fileno(self):
        return -1                                    # no change watch, so process() does nothing


def test_a_reader_that_stalls_ends_in_a_warning_not_in_counts(tmp_path, settings):
    """journald rotates one file at a time (v259), so the game's file can go unread while
    cron lines, in the system file, are still read. The watermark must stay behind."""
    from app.db import DB
    from app.engine import Game, GameError
    from app.ingest import Ingest
    from app.streams import Hub

    clock = FakeClock()
    stop = clock() + 30 * US
    journal, js = FakeJournal(), FakeStream()
    journal.rotate()                                 # files[0]: system, files[1]: deploy's
    agent = ja.Agent(js, BlindReader(journal), tmp_path / "cursor", "ubuntu-server", UID,
                     open_watch=journal.reader)

    async def script():
        journal.append(game_start("a", stop - 10 * US))
        await until_sent(js, 1)
        journal.rotate()                             # deploy's file only
        journal.append(game_start("b", stop - 2 * US), game_start("a", stop + 2 * US))
        journal.files[0].append(cron_start(stop + 5 * US))
        await until_sent(js, 2)
        await asyncio.sleep(0.2)
        assert [s for s, _ in js.sent] == ["jobs.start.game.a", "jobs.start.project.health-check"]

    follow_while(agent, script)
    assert agent.watermark_us == stop - 10 * US

    db, hub = DB(settings.db_path), Hub()
    game = Game(db, hub, settings, clock=clock)
    ingest = Ingest(settings, db, hub, game, clock=clock)
    ingest.connected = True
    game.set_offset(0.0002, clock())
    game.start()
    clock.t = stop
    game.stop()
    ingest.handle([heartbeat_msg(agent.watermark_us)])
    clock.t = stop + 6 * US                          # heartbeats kept coming; the watermark did not move
    ingest.handle([heartbeat_msg(agent.watermark_us)])
    assert ingest.alive()                            # so the agent looks healthy ...
    assert not game.counts_final()                   # ... but the counts do not become final
    assert "counts not final" in game.counts_warning()
    clock.t = stop + 60 * US
    game.lock_if_due()
    with pytest.raises(GameError) as err:
        game.reveal()
    assert err.value.status == 409 and game.state == "locked"
