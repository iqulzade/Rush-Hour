# Rush Hour on the Server: Game and Graphs Architecture

The cron server stamps every job start and streams it to the web server, which alone
runs the game rules and serves both tabs through Cloudflare Tunnel.

Version of 2026-11-23. The web server (10.13.2.3) is Windows Server; the cron server
(10.13.2.4) is Ubuntu.

## At a glance

```
 10.13.2.4  Ubuntu (cron server, clock source)
 ┌──────────────────────────────────────────────────────────────────┐
 │ timers A,B,C (user units) ─┐                                     │
 │ 17 project jobs (root) ────┴─> systemd journal ─> job-agent ──┐  │
 └───────────────────────────────────────────────────────────────┼──┘
                                       NATS over the LAN, :4222   │ (one way)
 10.13.2.3  Windows Server (web server)                           v
 ┌──────────────────────────────────────────────────────────────────┐
 │ cloudflared <──SSE── FastAPI app (only authority) <── NATS JetStream │
 │      │                    │                                       │
 │      │                 SQLite (WAL)                               │
 └──────┼───────────────────────────────────────────────────────────┘
        │ HTTPS
   Cloudflare (rush.baysarb.com only, 1 rate-limit rule)
     └── student phones: Live tab, Game tab (QR + PIN)

 Team admin page (Start, Stop, Reveal): a browser on 10.13.2.3 itself at
 http://127.0.0.1:8000, reached by Remote Desktop over NetBird; never through Cloudflare.
```

Job events move one way, from 10.13.2.4 to 10.13.2.3. SSH from 10.13.2.3 to
10.13.2.4 exists only for deploys, as a no-sudo user, with a passphrase-protected key.

## Enterprise patterns we borrow

| Pattern | Source | How we use it |
|---|---|---|
| Event time, not arrival time | Apache Flink | Counts use the journal timestamp from 10.13.2.4 |
| Watermarks | Apache Flink | Counts lock once the agent has read past Stop |
| Durable, replayable event log | NATS JetStream | One stream; dedup by `Nats-Msg-Id`; replay after restart |
| Authoritative server | Gambetta, client-server games | Phones send inputs; server owns clock, state, score |
| Zero-trust edge | Cloudflare Tunnel | No inbound ports; only the public site goes out, the admin page stays on the server |
| Limits on business flows | OWASP API Top 10 2023 (API4, API6) | One answer, hard deadline, rate limits |
| Session join codes | Kahoot PIN | One 6-digit PIN for every game (169241, printed in the slides with its QR, the user's decision of 30 Nov); joining closes at Stop |

## Cron server (10.13.2.4)

Only runs jobs and reports them; never takes runtime commands from the web server.

| Unit | Schedule | Settings |
|---|---|---|
| game-a.timer | every 4 s from second 2 | `OnCalendar=*:*:02/4`, `AccuracySec=1us` |
| game-b.timer | every 6 s from second 0 | `OnCalendar=*:*:00/6`, `AccuracySec=1us` |
| game-c.timer | every 10 s + random 0–10 s | `OnCalendar=*:*:00/10`, `RandomizedDelaySec=10s`, `AccuracySec=1us` |

- The timers are systemd **user** units of `deploy` (no sudo, linger on), so deploys
  need no root. systemd's default `AccuracySec` is 1 min, so 1us is required. C draws a
  new random delay every run unless `FixedRandomDelay` is set; it stays off.
- **job-agent** (Python, python3-systemd) follows the journal (`deploy` is in
  `systemd-journal`) and publishes each start as `{id, job, kind, ts_us, host}` on
  `jobs.start.<kind>.<job>`. The journal cursor is the event id and the
  `Nats-Msg-Id`. It resumes from its saved cursor after any restart and publishes a
  heartbeat every second with the watermark: the time (`ts_us`) of the newest A, B or C
  start it has sent, never the clock, so it stands still if reading stops.
- A start's time (`ts_us`) is when its message reached journald
  (`_SOURCE_REALTIME_TIMESTAMP`), so a busy journald cannot move it to another second.
- Kept lean: only job-agent and chrony are added. Everything else is on 10.13.2.3.

## Between the servers

Path of one start: journal entry → job-agent → NATS on 10.13.2.3:4222 → JetStream
on disk → app consumer → SQLite and live views → SSE through cloudflared.
Budget for the first four steps: 50 ms at p99 (measured 23 Nov: median 18 ms, p99 38 ms,
max 70 ms; journald announces new entries late, so job-agent looks every 30 ms); the
admin page shows each event's age.

| Option | Fit |
|---|---|
| NATS JetStream (pick) | Small binary, Windows service, storage, replay from a time, dedup |
| Direct HTTP POST | Loses events while the app restarts; no replay |
| Kafka | Far too heavy for ~30 starts a minute |
| Redis Streams | A second datastore next to SQLite |

**Clock.** chrony on 10.13.2.4 syncs to the internet pool and serves 10.13.2.3.
Windows Time on 10.13.2.3 syncs only from 10.13.2.4
(`w32tm /config /manualpeerlist:10.13.2.4,0x8 /syncfromflags:manual /update`).
Windows Time is looser than chrony, so measure the offset
(`w32tm /stripchart /computer:10.13.2.4`); target under 1 ms, shown on the admin page.
The app takes one such NTP sample every 64 s and allows Start only under 1 ms, and only
if the watermark is at most 10 s old, so a stalled job-agent shows before the class plays.

**Stop cut-off.** Count whole seconds from the first full second after Start up to,
but not including, the second in which Stop was pressed (start inclusive, end
exclusive). Model and log use the same window. After Stop, counts lock once the
watermark passes Stop + 1 s; over 5 s shows a warning instead of a result. A and B
leave gaps of 2 or 4 s, so with the once-a-second heartbeat this takes 3.0 s after Stop
at the median and 6.0 s at most; the warning shows from Stop + 6 s (Stop + 1 s + 5 s).

## Web server (10.13.2.3, Windows Server)

| Component | Runs as | Listens on | Reachable from |
|---|---|---|---|
| cloudflared | Windows service `rush-tunnel` (LocalService, Manual) | outbound only; metrics 127.0.0.1:20250 | Cloudflare |
| FastAPI app (uvicorn, 1 worker) | Windows service `rush-app` (WinSW, LocalService) | 127.0.0.1:8000 | cloudflared |
| nats-server + JetStream | Windows service `nats-server` (LocalService) | 10.13.2.3:4222 | 10.13.2.4 and localhost |
| SQLite (WAL) | file | – | the app |
| NATS monitoring | – | 127.0.0.1:8222 | localhost |

- One worker: a single authority for game state. SQLite suits low-to-medium traffic.
- App modules: ingest (durable consumer, replays after restart), engine (states,
  deadline, scoring), model (imports `game_model.py` for the game and `team5_model.py`
  for the 17 jobs), streams (SSE), static web.
- SSE, not WebSockets. Cloudflare cuts a response silent for 125 s; FastAPI's SSE
  pings after 15 s of silence. Messages carry `id` (for `Last-Event-ID`) and server
  time. No compression on stream routes.

## Live tab

Each job has its own lane over time (the Grafana state-timeline idea), drawn with
Apache ECharts.

| View | Shows | Updates |
|---|---|---|
| Today, all 17 jobs | 24 h lanes: scheduled ticks, real starts as dots, shared minutes shaded | live |
| Next meetings | next five minutes where 2+ jobs start together, with countdowns | every second |
| One job, explained | cron line, congruence t ≡ a (mod p), which jobs it meets by the gcd rule | on click |
| Game jobs A, B, C | one-minute wheel | only after Reveal |

The server keeps A, B, C secret from Start to Reveal (rule 4): it sends none of their
events. The page goes further and shows them only after a reveal, because a minute of
watching the wheel in Lobby would show A and B starting together 5 times and give
question 1 away. Until then the wheel is hatched: "hidden until a game is revealed". Charts: title states the point, no gridlines, values on bars, gray
for shared minutes, red only when a heavy job is involved.

## Game tab

| State | Ends by | Students can | A, B, C: server sends / page shows |
|---|---|---|---|
| Lobby | admin Start | join with the PIN | sent / hidden |
| Running | admin Stop, without warning | join, watch Live tab | not sent |
| Guessing | 30 s deadline | answer both questions once | not sent |
| Locked | admin Reveal, once counts are final | wait | not sent |
| Revealed | admin New game | see results, charts, leaderboard | sent / shown, meetings marked |
| Discarded | admin New game | see that the game ended without results | sent / hidden |

Any game before Revealed can be discarded by the admin, for example when job-agent is
down after Stop and the counts can never become final.

Questions: (1) how many times A and B started in the same second; (2) how many times
C started in the same second as A or B.

Rules the server enforces:
- **Time:** only the admin moves states (logged with server time); answers count only
  in Guessing and only if they reach the server before the deadline.
- **Score:** after counts are final; Q1 max 1000, Q2 max 2000; minus 10% of the max per
  unit off; ties go to the earliest answer received.
- **Misuse:** PIN to join (closes at Stop); signed HttpOnly session cookie per phone;
  unique nicknames; one answer per question (DB unique constraint), immutable;
  integers 0–9999; rate limits per player (slowapi) plus one Cloudflare rule per IP
  over 10 s, set high because a class may share one IP; nothing about A, B, C leaves
  the server before Revealed.

At the end: A, B, C on one timeline with every A–B meeting and C hit marked; model
answers next to real counts; a chart of the guesses with the answer highlighted; every player
with their rank, answers, points and time (the seconds from Stop to their answers), on the
phones and on the admin page's board for the projector.

On the phone (`static/js/game.js`): the QR link `#game&pin=…` fills in the PIN, which then
leaves the address bar; a line of stops shows where the game is; in Lobby and Running a
"How the game works" box gives the rules (the jobs, what counts, the questions, the points,
the ties; 30 Nov); Running counts up from Start; Guessing shows the countdown to the server's
deadline (also in the top bar) and how long the game ran, Stop minus Start. Until
Reveal no screen shows a counted second or the second of Start or Stop (28 Nov), so question
1 can't be read off: the clocks show hours and minutes only, and the counted seconds come at
the reveal, from the server's results (`window`: S, E, seconds), so that the page never
applies the counting rule itself. Both answers go with one press of "Send answers" (an empty
box scores 0); the press is final. Phones that
joined keep their screen on from Start to Reveal (Screen Wake Lock) and are taken to the
Game tab when the answers open and when the results come. The reveal shows the seconds
grid (`grid.js`: a row per minute, a column per second, A–B meetings red, C hits ringed)
and a dot plot of everybody's answers per question (`guesses.js`), both drawn from
`/api/results` only. `/api/me` answers `{"joined": false}` to a phone without a player
cookie (it asks on every load) and still refuses a forged cookie (401).

## Security

- No inbound ports from the internet on either server; cloudflared connects outward, and
  only while somebody has started `rush-tunnel`: for tests, rehearsals and class.
- Runtime data flows one way: only job-agent connects, to NATS on 10.13.2.3:4222.
- Deploy SSH: from 10.13.2.3 to `deploy@10.13.2.4`, no sudo, passphrase-protected key
  held in the Windows ssh-agent of the developer's own account, never the app's.
- Firewalls: OPNsense (10.13.2.1) is the only way into 10.13.2.0/29. A floating rule
  there blocks TCP 4222 to 10.13.2.3 in both directions, so only 10.13.2.4 (on the same
  switch) can reach NATS; the Windows firewall on 10.13.2.3 is off. 10.13.2.4 allows SSH
  and NTP only from 10.13.2.3 (plus your own admin access).
- 10.13.2.3 is also the domain controller of baysarb.com (BYSRB-DC01), so our services
  run with the fewest rights possible: as LocalService (no password, no identity on the
  network) with the service's own ID and one right instead of LocalService's, never
  LocalSystem. Only that ID, SYSTEM and Administrators can open a service's folder, and
  only SYSTEM and Administrators its registry key, where its secrets are
  (`deploy/service-lock.ps1`).
- NATS users: `agent` may only publish to `jobs.>`; `app` may only read the `JOBS`
  stream; `admin` is for one-time setup. Each user has its own reply prefix
  (`_INBOX_<user>`), so none can read another's replies.
- Admin page: not on the internet. The admin routes exist only for the name 127.0.0.1, which
  only a program on 10.13.2.3 sends, and never for a request that came through Cloudflare
  (`security.AdminNameOnly`); plus an app token. The team reaches it by Remote Desktop over
  NetBird (decided 28 Nov, instead of an admin name behind Cloudflare Access). The page
  (`web-server/admin/`) keeps the token in its browser tab (sessionStorage, never in an
  address), reads `/api/admin/status` every second, enables only the buttons the server
  allows (`can`) and asks before New game and Discard. Its stage view is what the projector
  shows while the class joins: the QR of `https://rush.baysarb.com/#game&pin=…` (from
  `/api/admin/qr`, drawn by `app/vendor/qrcodegen.py`), the PIN, the address and the number of
  players, nothing else. The PIN rides in the link's fragment, which no server or log
  receives.
- Players: only nicknames and answers stored; deleted after the presentation.
- Secrets: service environment variables and `~/rush/state/nats.env` (mode 600),
  never in the repo.

## Build plan

1. **Network and time:** ping between servers; Windows Time follows 10.13.2.4; offset
   measured and acceptable.
2. **Event stream:** nats-server with JetStream on 10.13.2.3, stream `JOBS`, port 4222
   open to 10.13.2.4 only.
3. **Cron server:** timers A, B, C and job-agent deployed; every start reaches the
   stream exactly once; stopping the agent for a minute loses nothing.
4. **Web app:** in two parts.
   - **4a, local:** FastAPI with the consumer, SQLite, the game engine, both SSE streams
     and the admin API on 127.0.0.1; three full test games with model == log for Q1.
   - **4b, online:** the app as a Windows service, Cloudflare Tunnel for the public site; the
     admin page stays on the server.

   If Q1's model and log counts ever differ at Reveal, the page shows both and lists the
   late stamp (each A or B start stamped outside its scheduled second: the second, the
   stamp, the delay) and any scheduled second with no start. Never hide the difference.
5. **Tabs:** Live tab first, then Game tab (states, rules, scoring, end charts). The admin
   page shows the status's `warning` (counts not final), `late_warning` (an A or B start
   more than 900 ms late in this game's window), `start_refused` (why Start is refused)
   and `watermark_lag_s` (the watermark's age).
6. **Tests:** 10 full games with model == log for Q1 every time and C hitting about a
   third of its runs; 60 simulated players; restart app and stop agent mid-game; drop
   Wi-Fi on a phone; one classroom rehearsal with real phones.
   - The tools (28 Nov): `test_game.py --streams --arrive --agent-outage`, `load_page.py` and
     `agent-pause.sh SECONDS DELAY`. A planned 20 s pause of job-agent, with no game, lost
     nothing: 94 starts in 3 minutes, each stored once, and the backlog sent within a second.
   - The load (28 Nov): 10 games of 60 streaming phones through Cloudflare, arriving over 30 s
     (games 25 to 34), passed every check.
     - Q1 log == model in all 10; C hit 18 of its 57 runs (32 %), inside the 99 % range of a
       third.
     - The phones heard each change of state in 36 to 54 ms (median), p99 at most 107 ms.
       Answers took about 0.5 s, with all 60 answering in the same second.
     - The first 10 games (15 to 24) held the same, but 2 of their 1200 phone streams missed the
       Start or the Reveal. Most likely the tool's own phones gave up after a TLS error, where a
       browser connects again. Fixed in 8eb2005; none was cut in games 25 to 34.
   - The page's files come through at about 100 requests a second on this server (2 cores at
     1.8 GHz, the test client included). 31 phones that load the page in the same second have it
     in 9.3 s, 60 in 17.8 s; a class that scans the QR over half a minute does not queue. Left as
     it is (28 Nov), to be judged again at the classroom rehearsal.
   - The agent stopped in the middle of a game (28 Nov, game 35, a planned 120 s pause). The
     counts waited with the warning, and Reveal was refused until job-agent was back. Then Q1 was
     exact (5 == 5), and every start of those 6 minutes was stored once.
   - The app's process ended in the middle of a game (28 Nov, game 37, 30 streaming phones). It
     was back in 4.4 s with the same game and every player. All 60 phone streams were back
     within 9.1 s of the app, and Q1 was exact (7 == 7).
     - With 60 phones on one address (game 36), the 120 streams' reconnects most likely went over
       Cloudflare's rate rule (400 per 10 s), which then blocks the address for 10 s.
   - A phone in airplane mode for about 30 s while Running (28 Nov, game 38) caught up in a few
     seconds, with no error and no reload, and both its answers arrived.

## Sources

- Cloudflare Tunnel FAQ: https://developers.cloudflare.com/cloudflare-one/faq/tunnel/
- Cloudflare connection limits: https://developers.cloudflare.com/fundamentals/reference/connection-limits/
- Cloudflare rate limiting rules: https://developers.cloudflare.com/waf/rate-limiting-rules/
- NATS JetStream: https://docs.nats.io/nats-concepts/jetstream
- JetStream headers: https://docs.nats.io/reference/jetstream/api/headers
- JetStream consumers: https://docs.nats.io/nats-concepts/jetstream/consumers
- Flink time: https://ci.apache.org/projects/flink/flink-docs-master/docs/concepts/time/
- Flink streaming analytics: https://ci.apache.org/projects/flink/flink-docs-master/docs/learn-flink/streaming_analytics/
- Gambetta: https://gabrielgambetta.com/client-server-game-architecture.html
- OWASP API Security Top 10: https://owasp.org/projects/api-security-project
- Kahoot PIN: https://support.kahoot.com/hc/en-us/articles/360000109048
- systemd.timer: https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html
- chrony examples: https://chrony-project.org/examples.html
- FastAPI SSE: https://fastapi.tiangolo.com/tutorial/server-sent-events/
- SQLite uses: https://www.sqlite.org/whentouse.html
- slowapi: https://slowapi.readthedocs.io/
- Grafana state timeline: https://grafana.com/docs/grafana/latest/panels-visualizations/visualizations/state-timeline/
- ECharts dynamic data: https://echarts.apache.org/handbook/en/how-to/data/dynamic-data
