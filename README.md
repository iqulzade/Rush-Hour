# Rush Hour on the Server

[![tests](https://github.com/iqulzade/Rush-Hour/actions/workflows/tests.yml/badge.svg)](https://github.com/iqulzade/Rush-Hour/actions/workflows/tests.yml)

A live classroom game with live graphs for MATH 301 (Team 5). Students use congruences, the gcd
rule and the Chinese Remainder Theorem to predict how often scheduled jobs on a real server start
in the same second. The server then scores their guesses against the jobs' logged start times.

We played it in class on 1 December 2026, on the students' phones.

## The game

Three jobs run on a Linux server all the time:

| Job | Starts | systemd timer |
|---|---|---|
| A | every 4 s, at seconds 2, 6, 10, … of each minute | `OnCalendar=*:*:02/4` |
| B | every 6 s, at seconds 0, 6, 12, … | `OnCalendar=*:*:00/6` |
| C | once in every 10 s, at a random second | `OnCalendar=*:*:00/10`, `RandomizedDelaySec=10s` |

1. **Join:** students scan a QR code (or type a PIN) and choose a nickname.
2. **Start and Stop:** the presenters press Start, talk about the model, and press Stop. The starts
   stay hidden; the phones show only how long the game has run.
3. **Answer:** after Stop, students have 30 s for two questions:
   1. How many times did A and B start in the same second?
   2. How many times did C start in the same second as A or B?
4. **Reveal:** the server shows every real start, the right answers, the model's prediction, and
   everybody's points.
   - Question 1 is worth up to 1000 points and question 2 up to 2000; each unit off costs a tenth.
   - With the same points, the earlier answers rank first.

Only whole seconds count: from the first full second after Start up to, but not including, the
second in which Stop is pressed.

## Run it on your computer

You need [Docker](https://docs.docker.com/get-started/get-docker/) (Docker Desktop on Windows or
macOS) and Git. Then:

```
git clone https://github.com/iqulzade/Rush-Hour.git
cd Rush-Hour
docker compose up --build
```

The first build takes a few minutes. Then:

1. **Find the admin token** in the log, on the line `Admin page: http://127.0.0.1:8000/admin/
   token: ...`. Later, `docker compose logs secrets` shows it again.
2. **Sign in:** open the admin page at http://127.0.0.1:8000/admin/ and paste the token.
3. **Join as students:** open the student page at http://127.0.0.1:8000 in a few tabs. Chrome's
   device toolbar (Ctrl+Shift+M) shows it as a phone. Join with PIN **169 241** and a nickname.
4. **Play:**
   - On the admin page press **Start**. It turns on once the clock check and the first job
     starts are in, within a few seconds.
   - Wait about a minute, then press **Stop**.
   - Answer in the student tabs within 30 s.
   - Press **Reveal**.

**Stopping and ports:**
- Stop with Ctrl+C or `docker compose down`; `docker compose down -v` also erases the games.
- Port 8000 taken? Set `RUSH_PORT=8080` first (PowerShell: `$env:RUSH_PORT=8080`) and use that
  port instead.
- Port 4222 taken, by another NATS? Set `NATS_PORT=4223` the same way, and use it in
  `NATS_URL` below.

**What runs:**
- **The real code:**
  - NATS JetStream with the production users and rights;
  - the JOBS stream, set up by the same script as on the real server;
  - the web app itself.
- **One stand-in, `docker/cron_standin.py`,** for the cron server:
  - it sends what job-agent would send, at the moments the systemd timers would start A, B, C and
    the 17 project jobs;
  - it answers the app's clock check, as chrony does.

**How it differs from the real setup:**
- **One computer, one clock,** so the clock check passes at once.
- **Nothing really runs on a cron server:** no systemd, no journal, no job-agent.
- **No Cloudflare:** only this computer can open the pages, so no phones over Wi-Fi.

**30 simulated players:** with Python 3.12 and `pip install -r web-server/requirements.txt`, one
full test game checks every rule against the demo:

```
docker compose cp app:/secrets/rush.env demo.env
NATS_URL=nats://127.0.0.1:4222 python web-server/tools/test_game.py --url http://127.0.0.1:8000 --secrets demo.env
```

- **In PowerShell:** run `$env:NATS_URL="nats://127.0.0.1:4222"` first, then the second line
  without its `NATS_URL=...` part.
- **`demo.env`** holds the demo's secrets, and git ignores it.

## The math

- **When A and B meet:**
  - A starts when t ≡ 2 (mod 4) and B when t ≡ 0 (mod 6).
  - They can meet, because gcd(4, 6) = 2 divides 2 − 0 (the gcd rule).
  - By the Chinese Remainder Theorem, the common solutions form one class modulo lcm(4, 6) = 12:
    t ≡ 6 (mod 12), five times a minute.
  - Question 1 is the number of such seconds in the counted window.
- **How often C hits:**
  - A and B together fill 20 of every 60 seconds, so each run of C lands on one of them with
    probability about 1/3.
  - Question 2's model is therefore an expected value; the real count from the log is what
    scores.
- **The 17 real jobs:** the team's report applies the same method to the 17 real jobs on the
  server (`shared/team5_model.py`):
  - which jobs can ever start in the same minute;
  - when they do (the general CRT);
  - how to move two of them apart.

  The page's Live tab draws the day's schedule of those jobs next to their real starts.

## How it works

```
 cron server (Ubuntu, also the clock source)
 ┌────────────────────────────────────────────────────────────────────┐
 │ timers A, B, C (user units) ─┐                                     │
 │ 17 project jobs (root) ──────┴─> systemd journal ─> job-agent ──┐  │
 └─────────────────────────────────────────────────────────────────┼──┘
   NATS over the LAN, one way                                      │
 web server (Windows Server)                                       v
 ┌────────────────────────────────────────────────────────────────────┐
 │ cloudflared <── SSE ── FastAPI app (the authority) <── JetStream   │
 │                              │                                     │
 │                         SQLite (WAL)                               │
 └────────────────────────────────────────────────────────────────────┘
        │ HTTPS through Cloudflare Tunnel
   student phones: the Live tab and the Game tab
   (the team's admin page stays on the web server itself)
```

- **The cron server:**
  - It runs the game timers as systemd user units with `AccuracySec=1us`, beside the 17
    project jobs.
  - `job-agent` follows the systemd journal and sends every job start to NATS JetStream on the
    web server, stamped with the time the journal recorded.
- **The web server:**
  - One FastAPI process is the only authority over the game. It stores the starts in SQLite,
    counts them, scores the answers, and serves the page with two Server-Sent Events streams.
  - A Cloudflare Tunnel puts only the public site online. The admin page (Start, Stop, Reveal)
    answers only on the server itself.
- **The clock:** the web server follows chrony on the cron server, and a game may start only
  while the two clocks agree to within 1 ms.

The rules the code keeps (from `CLAUDE.md`):
- **Event time, not arrival time:** every count uses the time the journal stamped on the cron
  server.
- **One-way data flow:** the cron server only publishes; the web server never commands it.
- **The game is a time window:** A, B and C run all the time; Start and Stop are only
  timestamps.
- **A, B and C stay secret during a game:** no public endpoint or stream sends their starts,
  counts or predictions before Reveal.
- **The server decides:** a phone sends only a join and two whole numbers. The clock, the
  deadline and the scores live on the server.

The full design is in [docs/architecture.md](docs/architecture.md).

## Repository

```
compose.yaml          the Docker demo: NATS, the app, and a stand-in for the cron server
docker/               its image, NATS config, secrets maker, and the cron server's stand-in
cron-server/          runs on the cron server: the timer units, job-agent, install.sh, rush-status
  project-jobs/       copies of the files that define the 17 project jobs (root's, for the record)
web-server/           the FastAPI app, the page (static/), the admin page, NATS config, tools, tests
shared/               the models: game_model.py (the game) and team5_model.py (the 17 jobs)
deploy/               PowerShell scripts that deploy the two servers
docs/                 the design, the one-time setup, the class runbook, the third-party files
.github/workflows/    the tests on GitHub
```

## Tests

On Windows, macOS or Linux, with Python 3.12, and Google Chrome or Chromium for the browser
tests:

```
cd web-server
python -m venv .venv
.venv/bin/pip install -r requirements.txt       # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest                      # Windows: .venv\Scripts\python
```

- **The suite:** 2644 tests, including every API route in every game state for secrecy, the
  job-agent's journal matching, and the scoring.
- **In the browser:** 13 tests drive the real pages in headless Chrome through its DevTools
  protocol (`tests/cdp.py`). The JavaScript modules' tests (`tests/js/`) run inside them, so
  Node.js is not needed.
- **Skipped where they can't run:**
  - without Chrome, the browser tests;
  - off Windows, the tests of the Windows folder permissions and of the Git Bash scripts.
- **On GitHub:** every push runs the tests on Ubuntu and Windows, and plays one full game
  against the Docker demo (`.github/workflows/tests.yml`).

## Running it on real servers

- **[docs/setup.md](docs/setup.md):** the one-time setup of both servers. That covers the SSH
  key, the cron server (as root), NATS and the Windows services, and Cloudflare.
- **Deploying:**
  - `deploy/cron.ps1` deploys `cron-server/` as an unprivileged user;
  - `deploy/web.ps1` installs the app as a Windows service.
- **A local run** next to the service: `web-server/tools/make_dev_secrets.py` once, then
  `web-server/tools/run_app.py --port 8001`.
- **`web-server/tools/test_game.py`** plays full test games against the running app, with up to
  60 simulated phones, and checks every rule.
- **`web-server/tools/check_online.py`** checks the site as the internet sees it.
- **[docs/class.md](docs/class.md):** the runbook the team followed in class.

## Results

- **Load:** 10 games with 60 phones each, through Cloudflare. Question 1's real count equaled the
  model's in every game, and C hit 18 of its 57 runs (32 %).
- **Faults:** in the middle of a game we stopped job-agent for 2 minutes, killed the app's
  process, and put a phone offline for 30 s. Every game still finished with exact counts.
- **The class:** on its morning a power cut stopped both servers. They were back with the clocks
  within 1 ms about an hour later, and the class played as planned.

## Built with

- **Server side:** Python 3.12, FastAPI, NATS JetStream (`nats-py`), SQLite, systemd and
  python3-systemd, chrony, and Cloudflare Tunnel.
- **The pages:** plain HTML, CSS and JavaScript, with no build step, and Apache ECharts for the
  Live tab's lanes.
- **Claude Code:** the project was written with Anthropic's Claude Code. The `CLAUDE.md` files
  hold the rules it worked by.

## License

- **This project:** MIT; see [LICENSE](LICENSE).
- **Third-party files** keep their own licenses, listed in [docs/vendor.md](docs/vendor.md):
  Apache ECharts, the Caladea and Courier Prime fonts, and Nayuki's QR Code generator.
- **Ubuntu's own files** among the copies in `cron-server/project-jobs/` keep their packages'
  licenses.
