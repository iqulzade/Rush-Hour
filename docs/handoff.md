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
| 5.6 Online: deploy, rate rule, `check_online.py` for the pages, rehearsal | **in progress**: tools done | see section 3 |
| 6 Tests: 10 games, 60 players, faults, classroom rehearsal | later | |

What runs where:

- **rush-app service:** commit 9565aa6 (deployed by the user on 28 Nov; all checks passed). The
  Game tab (94447b8) and the admin page (d8c12be) are committed but **not deployed**. The
  deployed commit is in `C:\rush-app\COMMIT`; only administrators can read it, and `web.ps1`
  prints it.
- **10.13.2.4:** job-agent and the timers as of 07dbf0f (deployed 25 Nov 21:09). Two later
  commits touch `cron-server/`, but only its `CLAUDE.md` and `setup-root.sh` (the user's root
  script). `ssh cron rush-status` lists the sha256 of every deployed file.
- **Tunnel:** `rush-tunnel` is installed, Manual, normally stopped.
- **Cloudflare:** cache rule `Rush Hour: never cache`; rate rule `Rush Hour flood` (400 requests
  per 10 s per IP). The rule still lacks `/api/schedule` and `/api/starts`: the full expression
  is in `docs/setup.md`, section 4 B.2.
- **Tests:** `python -m pytest` in `web-server/`: 2571 passed with the 5.6 tools (2557 at
  d8c12be). Ten of them (`tests/test_js.py`) drive headless Chrome.

## 3. What comes next

### Step 5.6, online

It is the last part of the approved step 5 plan. Its own plan, approved on 28 Nov, is the
current plan file (section 8). Both questions in it were answered yes: prove the rate rule with
`--rate-rule`, and rehearse with two games.

**Done:** the tools, committed as "Online checks for the pages, and a test game that waits for
a phone (build step 5.6)".
- `tools/check_online.py`:
  - checks that `/` and every file under `/static/` arrive byte for byte as `web.ps1` ships
    HEAD, with their types and the page's policy;
  - covers the admin page in its admin checks;
  - has `--rate-rule`.
- `tools/test_game.py --phones N` waits in Lobby until N real phones have joined.
- One trap: `git archive` gives the text files CRLF here (core.autocrlf), while the working tree
  has LF. So the online check compares with the archive, not with the working tree.
- Before the deploy, `check_online.py --local` duly failed: the service's `index.html` and
  files were those of 9565aa6.

**28 Nov, done:** steps 1 to 5 below.
- The user deployed 63cfd07 and started the tunnel. `check_online.py` passed every check, with
  `--local` and through Cloudflare.
- Game 1, by hand: everything held. The phone's countdown and the admin page's differ by under
  0.2 s, and the user wants no change there.
- The rate rule is not edited yet. The user asked why: it is the flood guard, not a capacity
  limit, and Cloudflare counts only the paths it lists. Their decision is open.
- Game 2, first try: the phone was not in time, so the script discarded game 10, as designed.
  It showed a gap: a QR scanned into a page that is still open changes only the address after
  "#", and the PIN did not reach the form. Fixed in the next commit (`GameTab.takePin`); the
  browser test now scans a new game's QR into an open page.

**Then:** the user deploys again and reloads the page on the phone once, so that it runs the new
code. Then game 2 again (step 6), the rate rule (7, if the user edits it) and the tunnel (8).

**The whole order:**
1. **The user** runs `powershell -File deploy\web.ps1` as administrator, from the repo root.
   It refuses while there are uncommitted or untracked files, or while a game is running.
2. **Claude** runs `check_online.py --local`: every check must pass now.
3. **The user** edits the rate rule to the expression in `docs/setup.md` 4 B.2, then runs
   `Start-Service rush-tunnel`.
4. **Claude** runs `check_online.py` through Cloudflare (about 3 minutes, no game).
5. **Rehearsal game 1, by hand.** The user runs it from the admin page, with their phone joining
   by the stage view's QR. Check:
   - the PIN is filled in, and the address bar loses it;
   - the screen stays on;
   - the wheel stays shuttered;
   - after Stop the phone switches to the Game tab, and its countdown matches the admin page;
   - at Reveal, Q1's model equals the log.
6. **Rehearsal game 2.** Claude runs
   `web-server\.venv\Scripts\python web-server\tools\test_game.py --url https://rush.baysarb.com --public-dns --admin-url http://127.0.0.1:8000 --phones 1`,
   and the user's phone joins by the QR. Locked during Running and woken after Stop, the phone
   must catch up. The script must end with "All checks passed."
7. **Claude** runs `check_online.py --rate-rule`, last and with no game: Cloudflare must refuse
   the requests, and the block must end after 10 s.
8. **The user** runs `Stop-Service rush-tunnel`. Then record the results here, and commit.

No real phone has scanned the QR yet; the rehearsal is the first time.

### Step 6, tests (plan mode first)

From `docs/architecture.md`:
- 10 full games, with Q1 model == log every time and C hitting about a third of its runs;
- 60 simulated players (twice the class, from one address);
- restart the app, and stop job-agent, in the middle of a game;
- drop Wi-Fi on a phone;
- one classroom rehearsal with real phones.

Playwright would be a new dependency: ask first.

### At the end of the project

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
  - step 5.6, the current one:
    `%USERPROFILE%\.claude\plans\jolly-humming-quilt-of-bbeefb36-07d7-4702-8d63-6af9446008b1.md`.
- **The earlier session's transcript:** `bbeefb36-07d7-4702-8d63-6af9446008b1.jsonl` in the same
  projects folder. It is 57 MB, and grep with context is too slow on it: search it with a short
  Python script.
- **Screenshots** were taken by scratch scripts on top of `tests/cdp.py`. They were not
  committed: write new ones the same way.
