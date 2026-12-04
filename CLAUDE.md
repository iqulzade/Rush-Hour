# Rush Hour on the Server — live game and graphs

MATH 301 Team 5. A live classroom game plus live graphs that show how scheduled
jobs start and collide. The math (congruences, gcd rule, CRT) is the point of the
project: the server must prove the model right, to the exact count.

Full design: `docs/architecture.md` (read it before any structural change).

Taking over in a new session or on another account? Read `docs/handoff.local.md` first: where
the build stands, what comes next, and the user's rules from the chat. It is a local file on
10.13.2.3, git-ignored and never published (the repo goes public on GitHub, 1 Dec). Update it
at the end of each step.

## Machines

| Host | OS | Role | How Claude reaches it |
|---|---|---|---|
| 10.13.2.3 | Windows Server | Web server: FastAPI app, NATS JetStream, SQLite, cloudflared. This repo lives here. | Local. Claude Code runs here. |
| 10.13.2.4 | Ubuntu Server | Cron server: the 17 project jobs, game timers A/B/C, job-agent, chrony (clock source) | `ssh cron` as user `deploy` (no sudo) |

## Hard rules (never break these)

1. **Event time, not arrival time.** Every count uses the timestamp the journal on
   10.13.2.4 recorded. Never use the time an event reached the web server.
2. **One-way data flow.** 10.13.2.4 only publishes to NATS on 10.13.2.3:4222. Nothing
   on 10.13.2.3 calls or commands 10.13.2.4 at runtime. SSH is for deploys only.
   (NTP only: Windows Time and the app's offset check every 64 s query chrony on
   10.13.2.4.)
3. **The game is a time window, not a job switch.** A, B, C run all the time. Start and
   Stop are timestamps stored by the web app. Never add code that starts or stops
   timers from the web app.
4. **A, B, C are secret during a game.** In states Running, Guessing and Locked, no
   public endpoint or SSE stream may send their events, counts or predictions.
5. **The server is the only authority.** Clock, state, deadline and score live on the
   server. Phones send only: join (nickname + PIN) and two integer answers.
6. **Never touch the 17 project jobs** or anything root-owned on 10.13.2.4. `deploy`
   has no sudo by design; do not ask for it and do not work around it.
7. **Never read or print secrets.** `.env` files and `secrets/` stay out of context.
   A diagnostic script may load `web-server/secrets/dev.env` into its own process only if
   it is committed in `web-server/tools/`, the user has seen it before it runs (again
   after every change), it only reads the stream, and it never prints or logs a value.
   (`run_app.py` and `test_game.py` load it to run the app and play test games.)

## Repo map

```
CLAUDE.md                 this file
README.md, LICENSE        for GitHub visitors; MIT (third-party files: docs/vendor.md)
docs/architecture.md      the design: patterns, servers, states, rules, build plan
docs/handoff.local.md     where the work stands, how the user works (local only, git-ignored)
docs/class.md             the team's runbook for running the game in class (1 Dec, 11:00)
web-server/               runs on 10.13.2.3 (Windows)      -> see web-server/CLAUDE.md
cron-server/              runs on 10.13.2.4 (Linux)         -> see cron-server/CLAUDE.md
  units/                  systemd user units (game timers, job-agent)
  install.sh              runs on 10.13.2.4 as deploy, installs and restarts units
  setup-root.sh           one-time setup, run BY A HUMAN as root, never by Claude
  rush-status             read-only status script, installed root-owned by setup
  show-project-jobs.sh    read-only: prints the 17 project jobs' files (for project-jobs/)
  project-jobs/           copies of root's files that define the 17 project jobs, for the
                          record: never deployed (cron.ps1 leaves them out), never edited
deploy/cron.ps1           copies cron-server/ to 10.13.2.4 and runs install.sh
deploy/*.ps1 (the rest)   run BY A HUMAN as administrator on 10.13.2.3: time-sync.ps1,
                          lock-nats.ps1, web.ps1 (the app as the service rush-app),
                          tunnel.ps1 (the service rush-tunnel; Manual: start it only for
                          tests, rehearsals and class)
shared/                   game_model.py (the game's Q1, Q2) and team5_model.py (the
                          report's model of the 17 jobs), used by the web app
compose.yaml, docker/     the Docker demo on one computer: NATS, the app, and a stand-in for
                          10.13.2.4 (docker/cron_standin.py); never used by the real servers
.github/workflows/        CI: the tests on Ubuntu and Windows, one test game against the demo
```

## Game jobs (all systemd user units under `deploy`, `AccuracySec=1us`)

| Job | Schedule | Timer |
|---|---|---|
| A | every 4 s from second 2 | `OnCalendar=*:*:02/4` |
| B | every 6 s from second 0 | `OnCalendar=*:*:00/6` |
| C | every 10 s + random 0–10 s | `OnCalendar=*:*:00/10`, `RandomizedDelaySec=10s` |

Periods must divide 60 and the start second must be below the period, or the rhythm
breaks at the minute boundary. A and B meet at seconds ≡ 6 (mod 12): 5 per minute.
A and B together cover 20 of 60 seconds, so each C run hits one with probability 1/3.

## Counting rule (model and log must use the same one)

Count whole seconds from the first full second after Start up to, but not including,
the second in which Stop was pressed. Lock counts only after the job-agent heartbeat
(watermark) passes Stop + 1 s. If that takes over 5 s, show a warning, not a result.

## How to work

- Start non-trivial work in plan mode and get the plan approved.
- Work through the build plan in `docs/architecture.md` one step at a time. Each step
  ends with a test that visibly passes. Commit after each step.
- Change only what the task needs. Keep it simple: no new services, frameworks or
  dependencies without asking.
- Every file under `cron-server/` must keep LF line endings (`.gitattributes` enforces
  this). Never save them with CRLF.

## SSH to 10.13.2.4

- The key has a passphrase and is loaded into the Windows `ssh-agent`. If `ssh cron`
  asks for a passphrase or hangs, **stop and ask the user to run `ssh-add`**. Never
  try to supply, store or remove the passphrase.
- Read-only check (pre-approved): `ssh cron rush-status`
- Deploy (asks every time): `powershell -File deploy/cron.ps1`
- Never pass a compound or quoted command to `ssh cron`. Anything beyond a deploy or
  `rush-status` goes into a script in `cron-server/`, gets reviewed, then deployed.
- No SSH to 10.13.2.4 from Start to Reveal: no deploy, no `rush-status`, no login. On
  24 Nov a deploy made an A start 0.89 s late, and `journalctl --rotate` had A and B
  stamped 0.91 s late; at 1 s a start counts in the wrong second.

## Verify before calling anything done

- Tests pass: `python -m pytest` in `web-server/`.
- After a cron deploy: `ssh cron rush-status` shows A, B, C timers active and
  job-agent running, and new `jobs.start.game.*` events reach NATS on 10.13.2.3.
- For game logic: model count == log count for question 1 in every test game.
