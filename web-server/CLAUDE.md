# web-server — runs on 10.13.2.3 (Windows Server)

One FastAPI process owns the game. NATS, SQLite and cloudflared sit beside it.

## Components

| Component | Runs as | Listens on | Reachable from |
|---|---|---|---|
| FastAPI app (uvicorn, **1 worker**) | Windows service (WinSW), service account `svc-rushhour` | 127.0.0.1:8000 | cloudflared only |
| nats-server + JetStream | Windows service | 10.13.2.3:4222 | 10.13.2.4 (job-agent) and localhost |
| NATS monitoring | same | 127.0.0.1:8222 | localhost only |
| SQLite (WAL mode) | file used by the app | – | the app only |
| cloudflared | Windows service (`cloudflared service install`) | outbound only | Cloudflare |

One worker on purpose: a single process is the one authority for game state.

## Stack

- Python 3.12, FastAPI with its built-in SSE (`fastapi.sse`, FastAPI >= 0.135),
  `nats-py` for JetStream, `slowapi` for rate limits, SQLite via `sqlite3`.
- Frontend: static HTML, CSS and plain JavaScript, Apache ECharts for charts.
  No build step, no frontend framework.
- `shared/game_model.py` is the game's model. For a window [S, E) of whole seconds,
  `q1(S, E)` gives question 1's exact answer and `q2_expected(S, E)` question 2's
  expected value. Import it; do not reimplement the math. Scoring uses the server's
  real counts; the model's numbers are shown only at Reveal.
- The real Q1 and Q2 counts use the plain journal stamps (`ts_us`), exactly as the
  counting rule in the root CLAUDE.md says: a start counts in the second its stamp falls
  in and is never moved to another second or slot. Only `nats/check_starts.py` counts a
  late-stamped C run for its own slot, and only to check the timers.
- `shared/team5_model.py` is the report's model of the 17 project jobs and stays as it
  is. The current schedule is V_NEW = `{**JOBS, **NEW_TIMES}` (two lines changed on
  13 Nov: offsite-sync now at :30, db-maintenance on Sunday at 01:30). Build the Live
  tab's scheduled ticks and next meetings from V_NEW, never from `JOBS` alone.

## App layout (create it like this)

```
web-server/
  app/
    main.py        FastAPI app, routes, startup/shutdown
    ingest.py      durable JetStream consumer on jobs.> -> SQLite + in-memory views;
                   stores each event id once (unique constraint) and ignores ids it
                   already has, even after JetStream's 24 h duplicate window
    engine.py      game state machine, deadline, scoring (pure functions, tested)
    streams.py     /stream/live and /stream/game (SSE)
    security.py    sessions, PIN, rate limits, admin check
    db.py          schema and queries
  static/          index.html (Live + Game tabs), admin.html, js/, css/
  tests/
  nats/            nats.conf, install-nats.ps1 (admin), setup_stream.py (JOBS stream +
                   rights check), check_starts.py (each start in a window stored once)
  requirements.txt
```

## Game states (server-only transitions)

Lobby -(admin Start)-> Running -(admin Stop)-> Guessing -(60 s deadline)-> Locked
-(admin Reveal, only after watermark >= Stop + 1 s)-> Revealed -(admin New game)-> Lobby.

- Joining: Lobby and Running only, needs the game's 6-digit PIN (carried in the QR).
- Answers: Guessing only, must reach the server before the deadline (server time).
- One answer per question per player: DB unique constraint. Integers 0–9999.
- Score after Locked: Q1 max 1000, Q2 max 2000, minus 10% of the question's max per
  unit off. Ties: the answer that reached the server first.

## Secrecy filter (rule 4 in the root CLAUDE.md)

Every outgoing message passes one function that drops `kind == "game"` events, counts
and predictions unless the state is Lobby or Revealed. Write a test that tries every
endpoint and stream in every state and asserts nothing about A, B, C leaks.

## SSE through Cloudflare

- Cloudflare cuts a silent response after 125 s: keep FastAPI's keep-alive ping on.
- Every message has an `id`; support `Last-Event-ID` on reconnect.
- No compression middleware on stream routes.
- Every message carries server time, so phones can show an accurate countdown.

## Windows specifics

- Time: Windows Time syncs only from 10.13.2.4:
  `w32tm /config /manualpeerlist:10.13.2.4,0x8 /syncfromflags:manual /update`.
  Check with `w32tm /stripchart /computer:10.13.2.4 /samples:5`. The admin page shows
  this offset; a game may start only if it is under 1 ms (measure; relax only if the
  user agrees).
- Firewall: inbound 4222 allowed from 10.13.2.4 only; 8000 and 8222 bound to
  127.0.0.1, so no inbound rule.
- Paths in code: use `pathlib`, never hard-coded backslashes.
- Secrets (NATS app password, cookie key) come from environment variables set on the
  service, never from files in the repo.

## Commands

- Dev run: `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
- Tests: `python -m pytest`
- Restarting the Windows services needs the user (admin rights): ask, don't try.
