# cron-server — runs on 10.13.2.4 (Ubuntu), edited here, deployed over SSH

The cron server only runs jobs and reports them. It is the machine we measure, so it
stays lean: only the game timers, job-agent and chrony are ours.

## What lives where on 10.13.2.4

| Thing | Owner | Location |
|---|---|---|
| 17 project jobs (cron + systemd) | root | untouched, never edit (copies: `project-jobs/`) |
| Game timers A, B, C + job-agent | `deploy` (user units) | `~/.config/systemd/user/` |
| job-agent code and venv | `deploy` | `~/rush/` |
| `rush-status` | root, read-only | `/usr/local/bin/rush-status` |
| chrony (clock source for 10.13.2.3) | root | set up once by the user |

`deploy` has no sudo, is in group `systemd-journal` (reads the whole journal) and
has linger enabled (user units run without a login).

## Units (in `units/`)

- `game-a.timer`, `game-b.timer`, `game-c.timer`: schedules from the root CLAUDE.md,
  all with `AccuracySec=1us`. Leave `FixedRandomDelay` off so C draws a new delay each
  run. Each timer starts a `Type=oneshot` service that runs `/bin/true`: the start
  itself is the event.
- `job-agent.service`: `Restart=always`, runs `~/rush/venv/bin/python ~/rush/job_agent.py`.

## job-agent (`job_agent.py`)

- Follows the journal with `systemd.journal.Reader` (python3-systemd), both system
  units (the 17 project jobs, cron `CMD` lines) and `deploy`'s user units (A, B, C).
  journald's "journal changed" signal comes up to 0.5 s after a write, on a fixed grid
  of 4 points a second, while the entry itself is readable at once (`pickup_probe.py`,
  23 Nov: 407 ms vs 6.8 ms median). Waiting for that signal, or for the journal's file
  descriptor, delays every start by about 0.4 s. So a watcher thread with its own
  reader looks every 30 ms (`LOOK_S`) and wakes the event loop only when it finds a new
  entry; the loop drains its own reader. The reader only sees what `JOURNAL_MATCHES`
  lets through. Measured 23 Nov: journal to NATS median 18 ms, p99 38 ms, max 70 ms;
  CPU 1.6 %. (A 20 ms look cost 2.9 % CPU on the event loop and 8.2 % via an executor.)
- Turns each job start into `{id, job, kind, ts_us, host}` (plus `note: "after boot"`
  for a timer run within 10 min of a boot) and publishes it to
  `jobs.start.<kind>.<job>` on NATS 10.13.2.3:4222 (`kind` is `game` or `project`).
- `ts_us` = the entry's `_SOURCE_REALTIME_TIMESTAMP`: when the start's message reached
  journald's socket (set by the kernel; it is also the time `journalctl -o short` shows).
  Without that field, `__REALTIME_TIMESTAMP`: when journald wrote the entry, which is late
  while journald is busy with its 5-minute sync or a rotation (24 Nov: A and B 0.91 s, a B
  0.51 s, all three on time by the source time). Never the send time. A start is stamped
  about 9 ms after its timer fires (systemd's own delay: 6–11 ms for 99% of A starts on
  23 Nov), so a C run that fires in the last ms of its slot is stamped in the next slot.
  The game counts it there; only `web-server/nats/check_starts.py` counts such a run for
  its own slot, to check the timers.
- `id` = the journal cursor, also sent as the `Nats-Msg-Id` header (dedup).
- Saves the last cursor to `~/rush/state/cursor` after each acknowledged publish and
  resumes from it on start; with no cursor it starts from local midnight. The journal
  is the buffer. On SIGTERM it finishes the send in progress, so a stop sends nothing twice.
- Looks for new journal files before every read (`next_entry()`): a reader goes by one
  numbering over all files it knows and skips what lies below its place in a file it
  learns of later. Without it, an outage of NATS with a rotation of deploy's file in it
  lost starts (24 and 25 Nov: 32.7 h, 20,409 A, B and C starts).
- Every second publishes `jobs.heartbeat` with the watermark and the number of duplicates
  the stream reported since the agent started. The watermark is the `ts_us` of the newest
  A, B or C start sent, never the clock, so it stands still when reading stops and the
  lock then waits. It must be the time the counts use: after a hang journald writes its
  whole queue as of now, so on the written time the first start would pass Stop + 1 s
  with the others unsent. Other entries do not move it: journald rotates one file at a
  time (v259), so cron's lines can still be read while the game's file is not. A and B
  leave gaps of up to 4 s, so in normal running it is up to about 4 s old.
- Matching, checked on real entries (23 Nov; `job_agent.match()` and its tests in
  `web-server/tests/`): one event per start. systemd: the "Starting ..." message
  (MESSAGE_ID 7d4958e842da4a758f6c1cdc7b36dcc5); its "Finished ..." message also has
  `JOB_TYPE=start`, so `JOB_TYPE` alone would count every start twice. cron: the
  `(root) CMD (...)` line (team5-collect's rule), recognized by `SYSLOG_IDENTIFIER=CRON`
  and `_UID=0` only, because some cron entries lack `_COMM` and `_SYSTEMD_UNIT`. Who
  logged an entry is checked with trusted fields (`_PID`, `_UID`, `_SYSTEMD_*`).
- The 17 project jobs and their names are the `JOBS` of `shared/team5_model.py`; a
  test fails if the agent's names drift from them. A root cron line that is not in the
  model is logged, never sent.
- `python3 job_agent.py --scan FROM TO [game|project]` lists the starts the journal
  holds in a window and sends nothing (for checks).
- `python3 pickup_probe.py [SECONDS]` measures how long new starts take to reach a
  journal reader, waiting for journald's signal vs looking every 10 ms (read-only).
- NATS credentials come from `~/rush/state/nats.env` (mode 600, created by the user).
  Never print or commit it.

## Deploy and check

- Deploy from 10.13.2.3: `powershell -File deploy/cron.ps1` (asks for approval).
  It copies this folder to `~/rush` and runs `install.sh` as `deploy`.
- `install.sh` must stay idempotent, refuse to run as root, and only touch `~/rush`
  and `~/.config/systemd/user`.
- Check: `ssh cron rush-status` (pre-approved, read-only). Before each game, read its
  list of A and B starts over 100 ms late in the last hour (by `ts_us`): at 1000 ms a
  start lands in the wrong second. Don't deploy during a game: deploys made starts up to
  0.9 s late on 23 and 24 Nov. `rush-status` is root-owned, so the user reinstalls it
  after a change. It also lists the sha256 of every deployed file (never `state/` or the
  venv): after a deploy, compare them with `git ls-files cron-server | xargs sha256sum`
  (`setup-root.sh` and `project-jobs/` are never deployed).
- `setup-root.sh` is for the user to run once as root. Never run or deploy it.
- `agent-pause.sh SECONDS [DELAY]` (a test helper) stops job-agent for SECONDS: at once,
  waiting in the session (step 3), or after DELAY by a one-off timer of deploy's own systemd
  (`rush-agent-pause`). The later mode returns at once, so a pause can come in the middle of a
  game with nobody logged in (step 6: `ssh cron bash rush/agent-pause.sh 120 75`, then
  `test_game.py --agent-outage`). Run it only with the user's yes, and never from Start to
  Reveal.

## The 17 project jobs' files

- `show-project-jobs.sh` (read-only) prints the files on 10.13.2.4 that start the 17
  project jobs, with each one's sha256, mode, text and base64. It hides a line that looks
  like a secret, and that file then gets no base64.
- `project-jobs/` holds the copies from 4 Dec 2026, each checked against the server's
  sha256; its README maps them to the 17 jobs. They are for the record only: never
  deployed (`deploy/cron.ps1` leaves them out) and never edited.
- Run the script (`ssh cron bash rush/show-project-jobs.sh`) only with the user's yes, and
  never from Start to Reveal.

## Line endings

All files here must be LF. A CRLF line breaks bash and systemd silently.
