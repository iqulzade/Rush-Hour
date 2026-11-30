# Handoff: where the work stands and how to go on

For a Claude Code session that takes over this project with no memory of the earlier ones
(for example on another account). Read the root `CLAUDE.md` first (it loads by itself), then
this file. Read `docs/architecture.md` before any structural change.

**Keep this file true:** in the commit that ends a step, update sections 2 and 3.
Status below: commit d8c12be, 28 Nov 2026. Times in the notes are Baku time (UTC+4).

## 1. The project in short

MATH 301 Team 5. Phones (at most 30 students and the teacher, maybe all behind one university
address) open https://rush.baysarb.com. The **Live tab** shows when the 17 project jobs on
10.13.2.4 start and collide. The **Game tab** asks two questions about game timers A, B and C
for a window [S, E) of whole seconds: Q1, in how many seconds both A and B start (exact, by
`shared/game_model.py`); Q2, how many C runs start in a second that holds an A or B start
(the model gives the expected value). The server must prove the model right to the exact count.

Data flows one way: timers and jobs on 10.13.2.4 -> systemd journal -> job-agent -> NATS
JetStream on 10.13.2.3:4222 (stream `JOBS`) -> the FastAPI app (Windows service `rush-app`,
127.0.0.1:8000, one worker, SQLite) -> phones through Cloudflare Tunnel (service `rush-tunnel`,
Manual). The admin page exists only at http://127.0.0.1:8000/admin/ on 10.13.2.3; the team
reaches it by Remote Desktop over NetBird.

| File | What it holds |
|---|---|
| `CLAUDE.md` | hard rules, machines, SSH rules, how to work |
| `docs/architecture.md` | the design, the game states, the build plan (steps 1 to 6) |
| `docs/setup.md` | what the user did once by hand: SSH key, both servers, Cloudflare |
| `docs/vendor.md` | every third-party file, pinned by version and source |
| `web-server/CLAUDE.md` | app layout, game rules, secrecy filter, hardening, commands |
| `cron-server/CLAUDE.md` | job-agent, the units, deploy and checks on 10.13.2.4 |

## 2. Where it stands

Branch `stage-1-timers`, never pushed. `origin/main` on GitHub holds only the first commit.
Don't push unless the user asks.

| Step | State | Commits |
|---|---|---|
| 1 Network and time | done | f4c91f7; b4183d5 (retry a lost time source every minute) |
| 2 Event stream (NATS) | done | 15bc283 |
| 3 Cron server: A, B, C and job-agent | done | ecb6967; job-agent fixes up to 07dbf0f |
| 4a Web app on 127.0.0.1 | done | 01b76bb |
| 4b Online: service, tunnel, admin page only on the server | done | 76322dc to c9c0e7b |
| 5.1 Pages: shell, CSP, fonts, `net.js`, `clock.js` | done | 701d4d3 |
| 5.2 Live data: `/api/schedule`, `/api/starts` | done | fff0ae0 |
| 5.3 Live tab: wheel, next rush hours, lanes, one job explained | done | 91fa4e8, 9565aa6 |
| 5.4 Game tab: join, every state, countdown, answers, reveal charts | done | 94447b8 |
| 5.5 Admin page and stage view with the join QR | done | d8c12be |
| 5.6 Online: deploy, `check_online.py` for the pages, rehearsal | done; the rate rule left as it is | 63cfd07, 3c4e533 |
| 6 Tests: 10 games, 60 players, faults, classroom rehearsal | **in progress**: 6.1 to 6.3 done; 6.4: the runbook, the changes before class, 30 s to answer, answer times to the millisecond, and the rules, admin timer and fixed PIN done; deploy and rehearsal next | 320ddc5, 8eb2005, fd6854d; see section 3 |

What runs where:

- **rush-app service:** commit ba455a3 (everything of 6.4: the changes before class, 30 s to
  answer, answer times to the millisecond, the rules, the admin timer, the fixed PIN 169241),
  deployed by the user on 30 Nov; New game showed 169 241. All checks passed after it:
  `check_online.py --local` and through Cloudflare (the page and its 33 files as committed),
  and test game 54 through Cloudflare with 30 players. Before it: 374ebce and 887e05e on 30 Nov,
  3c4e533 (step 5) on 28 Nov. The deployed commit is in
  `C:\rush-app\COMMIT`; only administrators can read it, and `web.ps1` prints it. Later commits
  that touch only docs need no deploy.
- **10.13.2.4:** `cron-server/` as of 320ddc5, deployed by the user on 28 Nov 20:26: job-agent
  and the timers unchanged since 07dbf0f, plus `agent-pause.sh` with its later mode.
  `ssh cron rush-status` lists the sha256 of every deployed file; all 15 matched the repo after
  that deploy. (`git ls-files | xargs sha256sum` in Git Bash marks each name with a `*`, the
  binary mode: compare without it.)
- **Tunnel:** `rush-tunnel` is installed, Manual, normally stopped.
- **Cloudflare:** cache rule `Rush Hour: never cache`; rate rule `Rush Hour flood` (400 requests
  per 10 s per IP). It does not list `/api/schedule` and `/api/starts`, by the user's decision
  (section 3); the expression with them is in `docs/setup.md`, section 4 B.2.
- **Tests:** `python -m pytest` in `web-server/`: 2612 passed with the rules, the admin timer
  and the fixed PIN (2611 with the changes before class, 2606 with the 6.3 fix). Thirteen of them (`tests/test_js.py`) drive
  headless Chrome.

## 3. What comes next

### Step 5.6, online: done on 28 Nov

Its plan was approved on 28 Nov; the plan file now holds step 6's, so this section is 5.6's
record. Both of its questions were answered yes: prove the rate rule with `--rate-rule`, and
rehearse with two games.

- **Tools (63cfd07):**
  - `check_online.py` checks that `/` and every file under `/static/` arrive byte for byte as
    `web.ps1` ships HEAD, with their types and the page's policy. Its admin checks cover the
    admin page, and `--rate-rule` proves the rule.
  - `test_game.py --phones N` waits in Lobby for N real phones.
  - A trap: `git archive` gives the text files CRLF here (core.autocrlf), while the working tree
    has LF. So the check compares with the archive. Before the deploy it duly failed: the
    service still had 9565aa6's files.
- **Checks:** `check_online.py` passed every check, with `--local` and through Cloudflare.
  Cloudflare changes no byte of the page and caches nothing.
- **Game 1, by hand** (admin page and the user's phone): everything held. The phone's countdown
  and the admin page's differ by under 0.2 s, and the user wants no change there.
- **Game 2, with 30 simulated players and the phone, through Cloudflare:**
  - Try 1: the phone was not in time, so the script discarded game 10, as designed. It showed a
    gap: a QR scanned into a page that is still open changes only the address after "#", and
    the PIN did not reach the form. Fixed in 3c4e533 (`GameTab.takePin`); the browser test now
    scans a new game's QR into an open page. Deployed.
  - Try 2, game 11: all checks passed. The phone was woken only after Reveal, though: the stage
    view covers the admin page's state. Close it with Esc after joining.
  - Try 3, game 12: all checks passed (Q1 5 == 5, a recount from the stream equal, nothing
    leaked, the scores right). The phone, locked during Running and woken in Guessing, answered
    both questions: 31 and 26 answers, the script's 30 and 25 plus the phone's.
- **The rate rule stays as it is** (the user's decision, 28 Nov). The user asked why to add
  `/api/schedule` and `/api/starts`, and was told: the rule is the flood guard, not a capacity
  limit. Cloudflare counts only the paths it lists, and `/api/schedule` costs the app about
  40 ms a call. Without the two paths, only the app's own limit guards them (1200 per minute per
  address and route). If the rule is ever edited, run `check_online.py --rate-rule` once, with
  no game.
- **For class:** after joining, close the stage view with Esc to see the game's state. Stop the
  tunnel after tests: `Stop-Service rush-tunnel`.

### Step 6, tests: in progress

Its plan, approved on 28 Nov, is the current plan file (section 8). Its "6.2 follow-up" (the
tool's phones, the page's files) was approved the same day, with both questions answered yes.
Both questions of the plan itself were answered yes:
- job-agent's outage is a planned pause (`agent-pause.sh SECONDS DELAY`), because stopping NATS
  would stop the app too: its service depends on `nats-server`;
- a runbook for the presenters goes in `docs/class.md`.

Sub-steps:
- **6.1 Tools: done on 28 Nov (320ddc5).**
  - `test_game.py` got `--streams` (players behave like the page on a phone), `--arrive`,
    `--agent-outage`, the phones' checks after a restart, and a closing table with two checks:
    Q1 == model in every game, and C hits inside the 99 % range of a third (11 to 30 of 60).
  - `agent-pause.sh` got its later mode.
  - New: `tools/load_page.py`.
  - Smoke runs through Cloudflare:
    - `load_page.py --phones 5`: 1.3 MB in 1.5 s.
    - Game 14, with 10 streaming phones: all checks passed. The page's data p99 172 ms, the
      state changes p99 20 ms, the answers p99 125 ms.
    - Its first try, game 13, failed on 2 of the 20 phone streams. The tool's phones did not
      wait for their streams to open, so two opened after the Start and missed it. Now a phone
      listens on both streams before it joins, as the page does. A snapshot counts as a state seen, and is
      itself checked for leaks.
  - Deployed by the user on 28 Nov 20:26. The deploy stamped one A start 509 ms late, as
    deploys do.
  - The trial pause, with no game (`agent-pause.sh 20 30`): JOBS got nothing from 20:35:24.7
    to 20:35:46.4, then the backlog within a second. `check_stream.py starts` over 20:34 to
    20:37 passed every check:
    - 94 starts, each stored once;
    - A, B and C all on schedule;
    - the heartbeat paused 22.9 s, with 0 duplicates;
    - A and B stamped 23 ms after their second at p99.
- **6.2 Load: done on 28 Nov (8eb2005).** The command: `test_game.py --games 10 --players 60
  --streams --arrive 30 --url https://rush.baysarb.com --public-dns --admin-url
  http://127.0.0.1:8000`, about 26 minutes, with no SSH or deploy meanwhile.
  - Before it, `check_stream.py lateness 1` found one A or B start over 100 ms in the hour: the
    deploy's, at 509 ms. Without it, the slowest was 31 ms.
  - **Games 15 to 24:** the math held in all 10. Q1 log == model, the recounts agreed, nothing
    leaked, the scores were right, and C hit 16 of its 58 runs. But 2 of the 1200 phone streams
    missed the Start or the Reveal.
    - Most likely the tool's own gap. A TLS alert on an open connection comes through httpx as a
      raw `ssl.SSLError`, and the recorder caught only `httpx.HTTPError`, so its task ended. A
      browser connects again.
    - Fixed in 8eb2005, with the plan's follow-up section: the phones connect again after any
      error, each game prints "phone streams cut: ...", and a failing stream tells its story.
  - **Games 25 to 34, the same command:** all checks passed.
    - Q1 log == model in all 10; C hit 18 of its 57 runs (32 %); no phone stream was cut.
    - The phones heard each change of state in 36 to 54 ms (median), p99 at most 107 ms.
    - Answers took about 0.5 s (median), at most 0.8 s, with all 60 answering at once.
  - **`load_page.py`** (every file byte for byte):

    | phones in the same second | slowest phone |
    |---|---|
    | 31 (29 files, 0.27 MB each) | 9.3 s |
    | 31 with the Live tab's charts (1.39 MB) | 11.1 s |
    | 60 | 17.8 s |
    | 60 with the charts | 21.1 s |

    - The limit is about 100 requests a second, not the bytes. Without Cloudflare, 31 phones
      took 6.8 s, and one file costs the app about 3.5 ms.
    - The server has 2 cores at 1.8 GHz, and the test client shares them.
  - **The user's decision (28 Nov):** the page's files stay as they are, and the speed is
    judged at the classroom rehearsal. If it is slow then, there are two options: Cloudflare
    keeps `/static/` (the biggest gain, but it reverses "never cache" and needs a purge at each
    deploy), or the app serves the files from memory.
- **6.3 Faults: done on 28 Nov**, one game each, with 60 streaming phones unless noted:
  - **The agent's pause: done on 28 Nov (game 35).**
    - One background command, so that the game starts only if the pause was planned:
      `ssh -o BatchMode=yes cron bash rush/agent-pause.sh 120 75` (with the user's yes), then
      straight away `test_game.py --games 1 --players 60 --streams --arrive 30 --agent-outage`
      with the Cloudflare options as in 6.2.
    - All checks passed:
      - job-agent was down at Stop, and the counts waited with the warning;
      - in Locked, Reveal was refused (409), and the counts were final as soon as job-agent was
        back;
      - Q1 5 == 5, and the recount agreed.
    - The event age's p99 was 118.6 s: the paused starts arrived late, and the counts, going by
      their stamps, were exact.
    - `check_stream.py starts` over 22:01 to 22:07 passed every check:
      - 187 starts, each stored once;
      - A, B and C on schedule;
      - the heartbeat paused 123.1 s, with 0 duplicates.
  - **The app's restart: done on 28 Nov (game 37, with 30 phones).** The command is
    `test_game.py --games 1 --players 30 --streams --arrive 30 --restart-wait 3`, with the
    Cloudflare options as in 6.2. The user ends the app's process (`python.exe` of LOCAL SERVICE)
    when the admin page shows Running.
    - **First try, game 36, with 60 phones.** The app was back in 6.8 s with the same game. Then
      the players' check failed, and the script crashed on an answer that was not JSON.
      - The app sent no error: cloudflared counted no 401 and no 5xx.
      - So most likely Cloudflare's rate rule. 60 phones whose 120 streams all reconnect send
        about 500 requests in 10 s, over the rule's 400.
      - Fixed in the tool (fd6854d): the probe and the check now name what they got. The user
        discarded game 36.
    - **With 30 phones, the class's size** (the plan's 6.3 follow-up, approved), all checks
      passed:
      - the app was back 4.4 s after its last answer, with the same game and every player still
        known;
      - all 60 phone streams were cut by the crash, then 87 of their tries got 502 while the app
        was down;
      - all 60 came back, the last 9.1 s after the app; no 429;
      - Q1 7 == 7, and the recount agreed.
  - **Wi-Fi: done on 28 Nov (game 38).**
    - The command: `test_game.py --games 1 --players 30 --phones 1`, with the Cloudflare
      options.
    - The user's phone joined by the stage view's QR, and was in airplane mode for about 30 s
      while Running.
    - All checks passed, and both of the phone's answers arrived: 31 and 26 answers, the
      script's 30 and 25 plus the phone's.
    - The user: the phone caught up in a few seconds, with no error and no reload.
- **6.4 Class.** The team presents on **1 December at 11:00** (+04).
  - **The runbook, `docs/class.md`:** written on 28 Nov, for the team.
    - It covers the checks before class, each game step by step, a table of what goes wrong and
      what to do, the rules during a game, and after class.
    - It says to show the QR a minute or two before Start, so that the class doesn't load the
      page in the same second.
    - Its texts quote the admin page and the phones word for word; keep them in step if those
      change.
  - **Changes before class** (the user's requests on 28 Nov). The plan is
    `before-class-approved.md` (section 8); its four questions were answered:
    1. One Send button; one box may stay empty (it scores 0).
    2. Every player in the results, with their time as seconds after Stop.
    3. That list on the admin page too, for the projector, after Reveal only.
    4. Question 1 made harder by hiding the counted seconds until Reveal. The user's first idea,
       a random hidden cut at both ends of the window, was weighed. It would have changed the
       counting rule three days before class, so the user chose hiding.
  - **What was built:**
    - `/api/results` lists everybody with `answered_s`;
    - the phone sends both answers with one press, and lists everybody with a Time column;
    - the admin page's board (Results, "Show the results on the projector") shows 16 to a
      column, with the right answers in red;
    - no counted second, and no second of Start or Stop, before Reveal. The phone's top-bar clock
      and the admin page's clock and notes show hours and minutes during a game.
  - **Not in the plan, done because the screenshot showed it:** the phone's own top-bar clock was
    the easiest way to read the Start second, so it too shows hours and minutes during a game,
    redrawn at once on each game message. The Live tab's wheel still sweeps its hand with the
    server's second: an analog dial, hard to read to the second.
  - **30 s to answer** (the user's request on 28 Nov, after the changes before class; the plan is
    `answer-30s-approved.md`, section 8). The user deployed it: on 30 Nov the service served the
    "0:30" page.
    - the deadline is Stop + 30 s instead of 60 s (`GUESS_US` in `app/engine.py`);
    - the phone's countdown and its bar, and the admin page's "Answers close", read the deadline
      from the server. Only two placeholders in `static/index.html` said "1:00";
    - `test_game.py --guess` defaults to 30. Against a service still on 60 s, pass `--guess 60`;
    - a dry run with 30 s set inside the test process found the 3 tests that assumed 60 s;
    - the visible check: a phone and the admin page in the first second after Stop read "0:30",
      "0:30 to answer" and "0:30 left".
  - **Answer times to the millisecond, one per press** (the user's two questions on 30 Nov, after
    a game on their phone; the plan is `answer-ms-approved.md`, section 8; deployed on 30 Nov):
    - why the phone showed two different "Sent at" clock times: one press sends one
      `/api/answer` per box, and the server stamps each on arrival, a few ms apart. The ranking
      already used only the later stamp;
    - now each sent box says "Sent. This answer is final.", and one line gives the press's time
      as the results will: "Your time: 11.123 s after Stop" (the later stamp, cut to the
      millisecond by `secondsAfter` in `static/js/clock.js`). After a reload the phone has no
      stamps and leaves the line out;
    - `answered_s` in `/api/results` is cut to the millisecond, not rounded, the same way; the
      phone's list and the admin board show "12.123 s".
  - **Rules on the phone, the game's length after Stop, the admin timer, one fixed PIN** (the
    user's four requests on 30 Nov; the plan is the current plan file, section 8):
    - "How the game works" (`#rules`) under the view in Lobby and Running, also under a join
      form: the questions, the jobs A, B, C, what counts, answering, points, ties, the reveal.
      The lists of questions in the Lobby and Running views went, so each screen shows them once.
      It doesn't say how to solve them;
    - Guessing shows "The game ran for 1:02": Stop minus Start, the "Running for" timer as it
      stood at Stop, for a phone that missed Stop. The second of Start stays hidden;
    - the admin page's big timer (`timerView`): up while Running, down to the lock with the
      game's length under it in Guessing, then the game's length. The small "Answers close" line
      went. `formatElapsed` moved to `static/js/clock.js` for both pages;
    - every game's PIN is `security.GAME_PIN` = 169241 (the user's choice), from the first New
      game after the deploy. It and its QR are in the slides: never change it. The QR as a PNG,
      made with `app/qr.py`: `C:\Users\iqulu5233adm\Desktop\rush-hour-join-qr.png`.
  - **Deployed and checked (30 Nov):** the user deployed ba455a3, and New game showed 169 241.
    - `check_online.py --local` and through Cloudflare: all checks passed. The page and its 33
      files arrived as committed, nothing was cached, and both streams stayed open 150 s.
    - Test game 54 through Cloudflare, 30 players: all checks passed.
      - Q1 log 5 == model 5, equal to a recount from the JOBS stream.
      - The counts were final 2.2 s after Stop; the deadline came 30 s after Stop.
      - Nothing about A, B, C reached a public stream or endpoint before Reveal.
      - All 31 players were listed best first.
    - These checks also cover 887e05e and 374ebce, deployed before without them.
  - **Next:**
    - a short check with the user's phone: scan the PNG, read the rules, play one game;
    - then the classroom rehearsal with real phones, following the runbook, before 1 Dec. No
      changes after it.

If a measurement shows a problem, show the numbers and propose; don't change the app on your
own. Playwright would be a new dependency: ask first.

### At the end of the project

- After the presentation, delete the players' nicknames and answers, as `docs/architecture.md`
  promises ("deleted after the presentation"). No tool does it yet. The service's database is in
  `C:\rush-app`, which only administrators can open, so plan it with the user.
- Delete the `presentation/` folder (the user's slide draft), after the user confirms.
- `shared/team5_model.py` mentions a `team5_log.py` that compares the report's model with the
  server log. It was never added to `shared/` and nothing needs it so far. Ask the user before
  writing one.

## 4. How the user wants the work done

- **Plans:** start every step or sub-step in plan mode. Show the plan before changing anything,
  and wait for approval.
- **Questions:** number decision questions and give each a short "Why:" saying what changes
  with the answer. Put your recommendation first.
- **Style:** short, plain sentences. When the user asks for steps "short", keep them short.
- **Finishing a sub-step:**
  - the tests pass;
  - there is a visible check: screenshots at 390x844 and 1280x800, or a test game;
  - a review with the code-reviewer or security-reviewer skill;
  - a commit named like "Admin page and the stage view with the join QR (build step 5.5)".
- **The report afterwards:** what was built, the test result, where the screenshots are, every
  difference from the plan, and what the user does next.
- **Deploys:** commit first, then deploy, so what runs is a known commit.
- **Data that disagrees** with the model or a check: show the values in a table, explain them,
  propose a fix, and wait. Never change the game's counts to make a check pass. An adjustment
  may live only in a check script (as in `web-server/nats/check_starts.py`).
- **Failure cases:** never call one handled without a test that shows it.
- **What the user does by hand.** Give exact commands and say what output to expect.
  - Every admin action on 10.13.2.3: `deploy\web.ps1`, `tunnel.ps1`, `time-sync.ps1`,
    `lock-nats.ps1`, and starting, stopping or restarting services.
  - The Cloudflare dashboard.
  - Typing secrets: the NATS passwords and `tools/make_dev_secrets.py`.
  - Everything as root on 10.13.2.4: `setup-root.sh`, reinstalling `rush-status`, and
    `sudo journalctl --rotate` for a rotation check.
  - The slides.
- **Skills** the user uploaded and wants used:
  - pages: frontend-design, dataviz, emilkowalski-skills:emil-design-eng,
    ui-ux-pro-max:ui-ux-pro-max;
  - reviews: code-reviewer, security-reviewer;
  - step 6: test-master, chaos-engineer, sre-engineer.

  Run a skill's scripts only with the venv Python, and never ones that call Gemini, Pexels or
  npx.

## 5. The user's rules from the chat

These are not in `CLAUDE.md`, and they stay in force.

- **NATS passwords:** the user chooses and types them. Never ask to see one.
- **Secrets on disk:** never open, print or commit `.env` files, `web-server/secrets/`
  (`dev.env`), `web-server/data/` (the databases) or `~/rush/state/nats.env` on 10.13.2.4.
- **The admin token:** never use the real one yourself. The tools that load `dev.env` (rule 7)
  use it inside their own process. To look at the admin page, run a throwaway app with a
  made-up token, as the tests do (`TOKEN` in `tests/conftest.py`).
- **Other systems:** leave the public server on NetBird alone. Never run or deploy
  `setup-root.sh`.
- **The other project's Windows service `Cloudflared`** stays untouched. Its command line may
  hold a token: compare it if you must, never print it.
- **Administrator rights:** never start anything on 10.13.2.3 that raises itself to
  administrator: WinSW commands, installers, `Start-Process -Verb RunAs`, scheduled-task tricks.
  UAC asks now, but the restraint is ours. To try a service script without rights, run
  `web.ps1 -FilesOnly` or `tunnel.ps1 -FilesOnly`, then `python -m app.serve`.
- **SSH.** Run `ssh cron ...` only in the PowerShell tool: Git Bash's ssh can't use the Windows
  ssh-agent, so it makes failed password logins on 10.13.2.4.
  - Without asking: only `ssh cron rush-status`.
  - A deploy (`powershell -File deploy/cron.ps1`) asks every time.
  - Anything else needs the user's yes, even a script that is already deployed, such as
    `job_agent.py --scan`.
  - A passphrase prompt or a hang: stop, and ask the user to run `ssh-add`.
- **Page checks:** headless Chrome against 127.0.0.1 only (`tests/cdp.py`), never Edge. Nothing
  is installed, and nothing leaves the server.
- **Dependencies:** no new services, frameworks or dependencies without asking. No Node, no
  build step.
- **The presentation draft** `presentation/Rush_Hour_on_the_Server.pptx` is for ideas only. It
  is git-ignored: never commit, publish or upload it. Fixing the slides is the user's part. Point
  out a slide that disagrees with the app (slide 7 says 43 pairs in 10 groups; the installed
  schedule has 37 in 12), but don't rewrite slides, and don't change the app to match a draft.

## 6. Decisions already made (don't reopen them)

- **The admin page** lives only on 10.13.2.3 (Remote Desktop over NetBird), never behind
  Cloudflare. The user decided this on 28 Nov.
- **The look, "Timetable":**
  - colours: white paper, fog #F2F2F2, rail #D9D9D9, graphite #595959, ink #262626;
  - signal red #C00000 only where it means something: errors, A-B meetings and the right answer
    after Reveal, Discard, failed checks;
  - fonts: Caladea for text, Courier Prime for every number, both served by the app;
  - light mode only.
- **Secrecy in the pages too:**
  - Before Reveal, no page shows a game's A, B or C starts, meeting seconds, model numbers or
    counts.
  - The Live tab's wheel stays shuttered in every state except Revealed, Lobby included.
  - `tests/test_secrecy.py` fails if a page file hints at the model's answers. That includes
    comments, such as "5 times".
- **The join QR** is on the admin page's stage view.
  - Its link is `https://rush.baysarb.com/#game&pin=NNNNNN`. The PIN sits in the fragment,
    which no server or log receives.
  - The page draws it from `/api/admin/qr`, which returns JSON because an image request can't
    carry the token. The code comes from the vendored `app/vendor/qrcodegen.py`.
  - Phones accept the PIN with a space ("123 456").
- **The admin token** stays in the admin page's sessionStorage, never in a URL.
- **Scoring and timing:** points reward accuracy; speed only breaks ties. The countdown is calm.
- **Cloudflare caches nothing, the page's files included.** On 28 Nov the user decided to keep
  it so, unless the classroom rehearsal shows slow loads (section 3, step 6.2).
- **Answers and results** (the user, 28 Nov):
  - one Send button for both answers; an empty box scores 0, and the press is final;
  - the results list everybody, with their time as seconds after Stop, on the phones and on the
    admin page's board for the projector.
- **Until Reveal no screen shows a counted second or the second of Start or Stop** (the user, 28
  Nov), so that question 1 is a guess. The counting rule itself stays as it is.

## 7. Working on this machine

- **Python:** always `web-server\.venv\Scripts\python`. A bare `python` may make pymanager
  install another Python.
- **Tests,** from `web-server/`: `.venv\Scripts\python -m pytest -q`.
  - The browser tests need Chrome at `C:\Program Files\Google\Chrome\Application\chrome.exe`.
  - A new `tests/js/*.test.js` file must be listed in `MODULES` in `tests/js/run.js`.
  - A new vendored file needs a row in `docs/vendor.md` and a pin in `tests/test_vendor.py`.
- **Dev run** next to the service: `.venv\Scripts\python tools\run_app.py --port 8001`.
  - Set `RUSH_DB` to a scratch file for a fresh game.
  - Its NATS consumer `rush-app` first drains its backlog, about 1,100 messages a second (a few
    minutes for a day). Start stays refused until then; watch `num_pending` at
    http://127.0.0.1:8222/jsz?consumers=true.
  - A test game against it: `tools\test_game.py --url http://127.0.0.1:8001`.
- **Leftover Chrome:** TaskStop on a background run leaves headless Chrome behind. End the
  processes whose command line holds `--user-data-dir=...cdp-...`.
- **Bash-tool heredocs** halve `\\` (a `\\b` became a backspace character) and sometimes fail
  on long quoted text. Write such edit scripts to a file with the Write tool, or use Edit. Then
  scan the edited files for control characters and U+00A0.
- **Line endings:** every file under `cron-server/` must be LF. Check by counting CR bytes with
  Python: `grep -c $'\r'` inside `$(...)` gives false alarms here.
- **DNS:** this network drops DNS over HTTPS. Public lookups use plain DNS on port 53
  (`tools/public_dns.py`).
- **Windows Time** takes about 30 minutes to settle after a restart, and an hour after a large
  offset. Never restart it, or rerun `time-sync.ps1`, shortly before a game. Start needs the
  offset under 1 ms and job-agent's watermark at most 10 s old.
- **Page code** runs under a strict CSP: no inline script or style, and no `innerHTML`. Server
  text goes in only through `textContent`. `el.style.transform = ...` works;
  `setAttribute("style", ...)` is blocked.
- **Headless Chrome:**
  - changing only the hash of the same URL doesn't reload the page: go through `about:blank`;
  - `textContent` includes hidden text: use `innerText` for what is shown;
  - fullscreen is refused, even with a user gesture.
- **Deploy scripts:** `web.ps1` and `tunnel.ps1` refuse to run while git lists any change or
  untracked file.
- **job-agent's follow loop:** a change to it needs one real rotation check. The user runs
  `sudo journalctl --rotate` on 10.13.2.4; then run `tools/check_stream.py starts` over the five
  minutes after it.
- **`rush-status`** is root-owned. After a change the user reinstalls it: give them its expected
  sha256 first, then check with `ssh cron rush-status`.

## 8. Outside the repo

- **Memory notes** (the same lessons, with their history):
  `%USERPROFILE%\.claude\projects\<folder named after this repo's path>\memory\`, index
  `MEMORY.md`.
- **The approved plans:**
  - step 5 (the pages): `%USERPROFILE%\.claude\plans\step-5-pages-approved.md`;
  - step 6, with its 6.2 and 6.3 follow-ups: `%USERPROFILE%\.claude\plans\step-6-tests-approved.md`
    (5.6's is recorded in section 3);
  - the changes before class (one Send button, everybody's results, the counted seconds
    hidden): `%USERPROFILE%\.claude\plans\before-class-approved.md`;
  - 30 s to answer: `%USERPROFILE%\.claude\plans\answer-30s-approved.md`;
  - answer times to the millisecond, one per press:
    `%USERPROFILE%\.claude\plans\answer-ms-approved.md`;
  - the current one, the rules, the game's length, the admin timer and the fixed PIN, which
    carries on the deploy and the checks after it:
    `%USERPROFILE%\.claude\plans\jolly-humming-quilt-of-bbeefb36-07d7-4702-8d63-6af9446008b1.md`.
- **The earlier session's transcript:** `bbeefb36-07d7-4702-8d63-6af9446008b1.jsonl` in the same
  projects folder. It is 57 MB, and grep with context is too slow on it: search it with a short
  Python script.
- **Screenshots** were taken by scratch scripts on top of `tests/cdp.py`. They were not
  committed: write new ones the same way.
