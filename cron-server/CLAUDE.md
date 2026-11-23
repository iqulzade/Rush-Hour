# cron-server — runs on 10.13.2.4 (Ubuntu), edited here, deployed over SSH

The cron server only runs jobs and reports them. It is the machine we measure, so it
stays lean: only the game timers, job-agent and chrony are ours.

## What lives where on 10.13.2.4

| Thing | Owner | Location |
|---|---|---|
| 17 project jobs (cron + systemd) | root | untouched, never edit |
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
- Turns each job start into `{id, job, kind, ts_us, host}` and publishes it to
  `jobs.start.<kind>.<job>` on NATS 10.13.2.3:4222 (`kind` is `game` or `project`).
- `ts_us` = the entry's `__REALTIME_TIMESTAMP`. Never the send time.
- `id` = the journal cursor, also sent as the `Nats-Msg-Id` header (dedup).
- Saves the last cursor to `~/rush/state/cursor` after each acknowledged publish and
  resumes from it on start. The journal is the buffer.
- Every second publishes `jobs.heartbeat` with "journal read up to t" (the watermark).
- Before writing the matcher, look at real entries:
  `journalctl --user -u game-a.service -o json -n 3` and the system journal for one
  project job. Match on structured fields (unit name, `JOB_TYPE=start`), not on
  message text. Reuse the parsing rules of `team5-collect`.
- NATS credentials come from `~/rush/state/nats.env` (mode 600, created by the user).
  Never print or commit it.

## Deploy and check

- Deploy from 10.13.2.3: `powershell -File deploy/cron.ps1` (asks for approval).
  It copies this folder to `~/rush` and runs `install.sh` as `deploy`.
- `install.sh` must stay idempotent, refuse to run as root, and only touch `~/rush`
  and `~/.config/systemd/user`.
- Check: `ssh cron rush-status` (pre-approved, read-only).
- `setup-root.sh` is for the user to run once as root. Never run or deploy it.

## Line endings

All files here must be LF. A CRLF line breaks bash and systemd silently.
