# web-server — runs on 10.13.2.3 (Windows Server)

One FastAPI process owns the game. NATS, SQLite and cloudflared sit beside it.

## Components

| Component | Runs as | Listens on | Reachable from |
|---|---|---|---|
| FastAPI app (uvicorn, **1 worker**) | Windows service `rush-app` (WinSW), LocalService with its own ID | 127.0.0.1:8000 | cloudflared (public site); a browser on this machine (admin) |
| nats-server + JetStream | Windows service `nats-server`, LocalService with its own ID | 10.13.2.3:4222 | 10.13.2.4 (job-agent) and localhost |
| NATS monitoring | same | 127.0.0.1:8222 | localhost only |
| SQLite (WAL mode) | file used by the app | – | the app only |
| cloudflared | Windows service `rush-tunnel`, LocalService with its own ID, **Manual** | outbound only; metrics 127.0.0.1:20250 | Cloudflare |

One worker on purpose: a single process is the one authority for game state.

## Stack

- Python 3.12, FastAPI with its built-in SSE (`fastapi.sse`, FastAPI >= 0.135),
  `nats-py` for JetStream, `slowapi` for rate limits, SQLite via `sqlite3`. slowapi is
  used only as decorators on the JSON routes: its ASGI middleware sends the response
  start again before every body chunk, which breaks SSE. The streams have no per-IP
  limit (a class shares one IP); Cloudflare's rate-limit rule covers them (step 4b).
- Frontend: static HTML, CSS and plain JavaScript, Apache ECharts for charts.
  No build step, no frontend framework.
- `shared/game_model.py` is the game's model. For a window [S, E) of whole seconds,
  `q1(S, E)` gives question 1's exact answer and `q2_expected(S, E)` question 2's
  expected value. Import it; do not reimplement the math. Scoring uses the server's
  real counts; the model's numbers are shown only at Reveal.
- The real Q1 and Q2 counts use the plain journal stamps (`ts_us`: when the start's
  message reached journald), exactly as the counting rule in the root CLAUDE.md says: a
  start counts in the second its stamp falls in and is never moved to another second or
  slot. Only `nats/check_starts.py` counts a
  late-stamped C run for its own slot, and only to check the timers.
- `shared/team5_model.py` is the report's model of the 17 project jobs and stays as it
  is. The current schedule is V_NEW = `{**JOBS, **NEW_TIMES}` (two lines changed on
  13 Nov: offsite-sync now at :30, db-maintenance on Sunday at 01:30). Build the Live
  tab's scheduled ticks and next meetings from V_NEW, never from `JOBS` alone.

## App layout

```
web-server/
  app/
    main.py        FastAPI app (create_app), routes, lifespan (ingest, clock, deadline)
    serve.py       runs it under uvicorn, the same way as the service and locally
    config.py      settings from environment variables; secrets never printed
    ingest.py      durable JetStream consumer on jobs.> -> SQLite -> hub ("rush-app" in
                   local runs, "rush-service" in the service); stores each event id once
                   (unique constraint) and ignores ids it already has, even after
                   JetStream's 24 h duplicate window
    engine.py      game state machine, deadline, scoring (pure functions, tested)
    streams.py     hub (ids, replay buffer), /stream/live and /stream/game (SSE)
    security.py    secrecy filter, headers, names, player cookie, PIN, nicknames, rate
                   limits, admin check
    clock.py       NTP offset to 10.13.2.4 every 64 s (the Start gate)
    schedule.py    the Live tab's day of the 17 jobs, by team5_model's own functions on
                   V_NEW (/api/schedule); /api/starts adds the real starts of today
    db.py          schema and queries
    qr.py          the join link (PIN in its fragment) and its QR code for /api/admin/qr
    vendor/        qrcodegen.py (third-party, pinned: docs/vendor.md)
  static/          the public page: index.html (Live + Game tabs), css/, js/ (ES modules:
                   live.js and game.js are the tabs; grid.js and guesses.js the reveal's
                   charts; wake.js keeps a playing phone's screen on), fonts/ and vendor/
                   (third-party, pinned: docs/vendor.md)
  admin/           the admin page, served at /admin/ only on the admin name: index.html,
                   admin.js (requests, buttons, stage view), admin-view.js (what to show,
                   tested in the browser), admin.css
  tools/           run_app.py (dev run), test_game.py (full test games),
                   check_stream.py (diagnosis: reads JOBS, see rule 7),
                   check_online.py (the site as seen from the internet; no secrets),
                   load_page.py (a class loading the page's files at once; no secrets),
                   public_dns.py (the online checks' public name lookup),
                   make_dev_secrets.py (the user runs it once)
  tests/           pytest; tests/js/ holds the modules' tests. tests/test_js.py runs them and the
                   real pages in headless Chrome on 127.0.0.1 through its DevTools protocol
                   (tests/cdp.py: phone emulation, console and CSP reports; no Node here, and
                   headless Edge prints nothing on this server)
  nats/            nats.conf, install-nats.ps1 (admin), setup_stream.py (JOBS stream +
                   rights check), check_starts.py (each start in a window stored once)
  data/            rush.db (git-ignored)
  secrets/         dev.env (git-ignored; Claude never opens, prints or commits it)
  requirements.txt
```

## Game states (server-only transitions)

Lobby -(admin Start)-> Running -(admin Stop)-> Guessing -(30 s deadline)-> Locked
-(admin Reveal, only after watermark >= Stop + 1 s)-> Revealed -(admin New game)-> Lobby.
Any state before Revealed -(admin Discard)-> Discarded -(admin New game)-> Lobby: it ends
a game without results, e.g. when job-agent is down after Stop and Reveal cannot come.

- Joining: Lobby and Running only, needs the PIN, carried in the QR. It is the same for every
  game, `security.GAME_PIN` = 169241: it and its QR are printed in the slides (the user's
  decision, 30 Nov), so never change it.
- The phone shows "How the game works" (`#rules` in `static/index.html`) in Lobby and Running,
  also under a join form; Guessing shows how long the game ran (Stop minus Start, the "Running
  for" timer as it stood at Stop). The admin page's big timer (`timerView` in
  `admin/admin-view.js`) counts up while Running, then down to the lock with the game's length.
- Answers: Guessing only, must reach the server before the deadline (server time).
- One answer per question per player: DB unique constraint. Integers 0–9999.
- Score after Locked: Q1 max 1000, Q2 max 2000, minus 10% of the question's max per
  unit off. Ties: the player whose last answer reached the server first.
- The phone sends both answers with one press of "Send answers" (one `/api/answer` per filled
  box, at once). An empty box scores 0, and the press is final, so a player's time is the press.
  `/api/results` lists every player with `answered_s`, the seconds from Stop to their last
  answer, cut to the millisecond (not rounded); the phones and the admin page's board (for the
  projector) show it. Right after the press the phone shows the same number once, from the
  stamps `/api/answer` returned ("Your time: 11.123 s after Stop"; `secondsAfter` in
  `static/js/clock.js`), and no clock time per answer: the two requests are stamped a few ms
  apart (the user's question, 30 Nov). After a reload the phone no longer has the stamps and
  leaves the line out.
- Until Reveal no screen shows a counted second or the second of Start or Stop, so question 1
  can't be read off and worked out (the user's decision, 28 Nov). The phones show no window and
  no "Started at"; the phones' top-bar clock and the admin page's clock and notes show hours and
  minutes only; the admin page's "Counted" waits for Reveal. The public state still carries
  `start_us`, `stop_us` and `window`, because the timers need them.
- Window [S, E): S = the second Start was pressed in + 1, E = the second of Stop.
  Q2 counts C starts stamped in a second of [S, E) that also holds an A or B start.
- At Reveal the results always carry the late stamps (A or B starts stamped outside
  their scheduled second) and the scheduled seconds with no start; if Q1's model and
  log differ, the page shows both counts and these lists.
- The admin status carries `late_warning` from Start on when an A or B start of the
  game's window was more than 900 ms late, or has not come 900 ms after its second: at
  1000 ms it counts in the wrong second. During a game the text names no job and no
  time; `late_starts` lists them after Reveal or Discard. It changes no count. C has no
  due second (its delay is random), so it cannot be late.

## Secrecy filter (rule 4 in the root CLAUDE.md)

Every outgoing message passes one function (`security.public`) that drops
`kind == "game"` events, counts and predictions unless the state is Lobby or Revealed;
`tests/test_secrecy.py` tries every public route (from `app.routes`) and both streams in
every state. Nothing public may change with each A, B or C start either: `/api/health`
has no event counts, and during a game the admin status leaves out event counts, event
ages and the watermark (it is the stamp of the newest A, B or C start, so even its lag
would show when they start).

## Hardening (from the 23 Nov security and code review)

- Request bodies over 4 KB get 413 before they are read; a 422 names the field and the
  problem but never echoes the input.
- `security.SecurityHeaders` (pure ASGI, so streams are untouched) adds `nosniff`,
  `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer` everywhere,
  `default-src 'none'` and `Cache-Control: no-store` to `/api` and `/stream`. For the
  streams it replaces FastAPI's `no-cache`: with that, Cloudflare kept copies of them on
  28 Nov while a cache rule made the name cacheable by mistake. Everything else (the pages
  and their files) gets `security.PAGE_CSP` (no inline script or style, nothing from other
  sites), a Permissions-Policy that allows only Screen Wake Lock, and `no-cache`.
- Limits: join 120/min per IP; answer 20/min and `/api/me` 300/min per player; state,
  results and health 1200/min per IP (a class shares one IP). Wrong admin tokens: after
  10 a minute from one IP, more get 429; the right token always works. uvicorn takes at
  most 400 connections. Each SSE client may fall 500 messages behind, then its stream is
  closed and the browser reconnects.
- ingest refuses stamps outside 2020 .. now + 60 s and watermarks ahead of now + 2 s:
  one unstorable number would otherwise stop ingestion for good, and a future watermark
  would mark counts final too early.
- Logged with the client IP, never a secret: wrong admin tokens, wrong PINs, refused
  cookies, rate-limit hits (at most once a minute per client and route).
- Nicknames are NFKC-normalized (a fullwidth "Ａyla" is "Ayla"); any script is allowed.

## Service mode (step 4b)

- `RUSH_COOKIE_SECURE=1`, `RUSH_PUBLIC_HOST` (rush.baysarb.com) and `RUSH_ADMIN_HOST`
  (127.0.0.1) belong together; `config.py` refuses half of it. The app then answers only
  these two names, cookies are Secure and HSTS is on (one day). Local runs set none of them.
- The admin page is not on the internet (the user's decision, 28 Nov): the team opens it on
  10.13.2.3 itself, by Remote Desktop over NetBird, at `http://127.0.0.1:8000`. Admin needs
  three things: the name 127.0.0.1 (only a program on this server sends it: the app listens
  on 127.0.0.1 and the tunnel passes only rush.baysarb.com), no Cloudflare header (any
  `cf-*`: Cloudflare adds them to every request it passes on, so no tunnel reaches an admin
  route), and the token. Otherwise every method gets the 404 of an unknown path.
  `security.AdminNameOnly` goes by the decoded path, as the router does; a test checks that
  every route with the admin check lies under `/api/admin`. No path rules in the tunnel:
  Cloudflare documents that odd URLs can slip past them.
- `app/serve.py` runs uvicorn the same way for the service and for local runs:
  `limit_concurrency` 400, proxy headers off (`client_ip` takes CF-Connecting-IP, and only
  from this machine), and a taken port is refused before the app can take events.
- The service has its own durable consumer and database, so a local run on another port
  works next to it.
- `deploy/web.ps1` (the user, as administrator) puts the committed state into
  `C:\rush-app` and installs or updates the service; it refuses with uncommitted changes
  or a running game. Only SYSTEM, Administrators and the service's own ID can open
  `C:\rush-app` and `C:\nats`; the registry keys, with the secrets, only the first two
  (`deploy/service-lock.ps1`; `tests/test_service_lock.py` tries the folder rules).
  Set an owner only before the rules: Windows then drops every OWNER RIGHTS entry.
- After a crash Windows starts the app again in 1 s, 1 s, then 30 s (`web.ps1` sets this on
  every run). Crash test on 28 Nov, process ended while Running: back 3.5 s after its last
  answer, the same game and players, Q1 exact. With the old 5 s wait and files unread for days
  it took 11.2 s (5.1 s wait, 1.1 s WinSW, 4.8 s Python); expect about 7 s from a cold start.
- `deploy/tunnel.ps1` (the user, as administrator; steps in `docs/setup.md`) installs
  `rush-tunnel` from `deploy/tunnel.yml`, for rush.baysarb.com only. It is Manual: start it
  only for tests, rehearsals and class. Never touch the other project's service `Cloudflared`.
- Cloudflare must never cache `/api` or `/stream`.

## SSE through Cloudflare

- Cloudflare cuts a silent response after 125 s: keep FastAPI's keep-alive ping on.
- Every message has an `id`; support `Last-Event-ID` on reconnect.
- No compression middleware on stream routes.
- Every message carries server time, so phones can show an accurate countdown.

## Windows specifics

- Time: Windows Time syncs only from 10.13.2.4:
  `w32tm /config /manualpeerlist:10.13.2.4,0x8 /syncfromflags:manual /update`.
  Check with `w32tm /stripchart /computer:10.13.2.4 /samples:5`. `app/clock.py` runs
  the same check with one sample every 64 s (the only runtime request to 10.13.2.4
  besides Windows Time's own, approved on 23 Nov). The admin page shows this offset; a
  game may start only if it is under 1 ms and at most 130 s old (relax only if the
  user agrees). Start also needs job-agent's watermark at most 10 s old (normally under
  6 s). In Lobby the admin status says why Start is refused (`start_refused`) and how old
  the watermark is (`watermark_lag_s`, hidden during a game).
- Firewall: inbound 4222 allowed from 10.13.2.4 only; 8000 and 8222 bound to
  127.0.0.1, so no inbound rule.
- Paths in code: use `pathlib`, never hard-coded backslashes.
- Secrets (NATS app password, admin token, cookie key) come from environment
  variables: the service's are in its locked registry key, copied there from `dev.env`
  by `deploy/web.ps1`; for local runs `tools/run_app.py`,
  `tools/test_game.py` and `tools/check_stream.py` load `secrets/dev.env`, which the user
  creates with `tools/make_dev_secrets.py`. Claude never opens, prints or commits that
  file; new diagnostic scripts follow rule 7 of the root CLAUDE.md.

## Commands

- Dev run: `.venv\Scripts\python tools\run_app.py --port 8001` (127.0.0.1, one worker; the
  service has port 8000).
- Test games against the running app: `.venv\Scripts\python tools\test_game.py --games 3`
  (the service: add `--public-host rush.baysarb.com`; a rehearsal with real phones that join by
  the stage view's QR: add `--phones 1`, and the game waits in Lobby until they are in). A
  class's load: `--players 60 --streams --arrive 30` (every player behaves like the page on a
  phone). A job-agent pause in a game: plan it first with `cron-server/agent-pause.sh SECONDS
  DELAY` (the user says yes), then add `--agent-outage`.
- The page's files for a class: `.venv\Scripts\python tools\load_page.py --phones 31 [--charts]`
- Starts stored once and on schedule: `.venv\Scripts\python tools\check_stream.py starts FROM TO`;
  how late A and B were stamped: `.venv\Scripts\python tools\check_stream.py lateness [HOURS]`
- The site through the internet (tunnel running, no game):
  `.venv\Scripts\python tools\check_online.py`. It also checks that the page and its files
  arrive byte for byte as `web.ps1` ships HEAD. `--local` tries it against the service (right
  after a deploy too). `--rate-rule` only proves that Cloudflare's rate rule counts
  `/api/schedule` and `/api/starts`: 600 quick requests, after which this server's address is
  blocked on the rule's paths for 10 s.
- Tests: `python -m pytest`
- Restarting the Windows services needs the user (admin rights): ask, don't try.
