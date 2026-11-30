# Running the game in class

For the team on 1 December, 11:00. Two people:
- **the admin**: runs the admin page;
- **the server's owner**: has the admin rights on 10.13.2.3 and the SSH key, for the steps marked
  *(owner)*.

The admin page is not on the internet. Connect with NetBird, open Remote Desktop to 10.13.2.3, and
use the browser there: `http://127.0.0.1:8000/admin/`. The students use
`https://rush.baysarb.com`.

## Before class

**The day before:** no deploys and no changes after the rehearsal. Don't restart either server
before class: after a restart the clock needs 30 to 60 minutes to settle, and Start waits for it.

**By 10:00 (owner)**, in PowerShell on 10.13.2.3:
1. As administrator: `Start-Service rush-tunnel`. This puts the site online.
2. In the repo folder:
   `web-server\.venv\Scripts\python web-server\tools\check_online.py`. It must end with "All
   checks passed".
3. `ssh cron rush-status`. Expect:
   - the timers `game-a`, `game-b` and `game-c` listed, with a next run a few seconds away;
   - `job-agent` "active (running)";
   - under "A/B stamp delays over 100 ms, last hour", "0 stamped over 100 ms late". If any start
     was late, ask Claude before the first Start.

**By 10:30 (the admin):**
1. Open the admin page and sign in with the admin token. The owner gives it to you in person.
   Never show it on the projector, and never send it in a chat.
2. In **Checks**, everything should be fine:
   - Clock: under 1 ms from 10.13.2.4;
   - NATS: connected;
   - job-agent: last heartbeat 0 to 2 s ago;
   - Watermark: under 10 s behind.
3. On your own phone, open `https://rush.baysarb.com`. The page should load and say "Live". The
   wheel stays covered until a game is revealed: that's intended.

**Optional, by 10:45 (owner):** one full test game with 30 simulated players, about 4 minutes:
`web-server\.venv\Scripts\python web-server\tools\test_game.py --url https://rush.baysarb.com --public-dns --admin-url http://127.0.0.1:8000`.
It must end with "All checks passed".

## Each game, about 4 minutes

1. **New game.** The page asks first; answer Yes. Use it only if the state shows Revealed or
   Discarded. The PIN is always **169 241**, so the QR in the slides works for every game.
2. **Show on the projector**, a minute or two before you want to start. The stage view shows the QR,
   the PIN, the address and the number of players.
   - Students scan the QR (on the projector or in the slides), or open `rush.baysarb.com` and type
     the PIN; spaces are fine.
   - Then they choose a nickname.
   - Under the form their phones show "How the game works": the jobs, what counts, the questions
     and the points. It stays there while the game runs.
   - If everyone opens the page in the same second, it can take up to 10 s to load. A minute
     of joining avoids that.
3. **Close the stage view** with Esc or Close once the class is in. Only now does the admin page
   show the state (Lobby) and the Checks.
4. **Start.** If it stays grey, read the warning under Checks (see "When something goes wrong").
5. **Running.** The server counts whole seconds, from the second after Start up to, but not
   including, the second in which you press Stop.
   - Late students can still join.
   - The big timer under the state counts up ("Running for"), like the one on the phones.
   - Talk about the model; press **Stop** whenever you like (about a minute works well).
6. **Guessing.** The students have 30 s to answer on their phones.
   - They fill in one or both boxes and press **Send answers** once. An empty box scores 0. With
     the same points, the earlier press ranks first.
   - Right after the press, each phone shows the student's time: the seconds from Stop until the
     answers arrived, to the millisecond ("Your time: 11.123 s after Stop").
   - The big timer counts down to the lock ("Answers close in"), with how long the game ran under
     it. The phones show that length too ("The game ran for 1:02").
   - "Answers" shows how many have answered each question.
   - The game locks by itself at the deadline.
7. **Locked.** Reveal turns on as soon as the counts are final, normally a few seconds after Stop.
   Press **Reveal**.
8. **Revealed.** Press **Show the results on the projector** (under Results). It shows the right
   answers, then everybody: rank, answers, points, and their time after Stop, to the millisecond
   (the same as on their phones). Esc closes it. The phones show each student's score, the
   counted seconds, and the same list.
9. **For another round, back to step 1.** The results stay stored. The phones show the join form
   again, with the PIN and the nickname filled in: the students press Join.

## When something goes wrong

| What you see | What it means | What to do |
|---|---|---|
| Start stays grey: "Start needs the clock offset to 10.13.2.4 ... under 1 ms" | The clock was measured too long ago, or is off by 1 ms or more. | Wait: it is measured every 64 s. If it stays for minutes, the owner checks with `w32tm /stripchart /computer:10.13.2.4 /samples:5`. |
| Start stays grey: "Start needs job-agent's watermark at most 10 s old" | The cron server's job starts are not arriving. | Wait a minute: job-agent restarts by itself. If Checks says NATS is not connected, the owner checks the service `nats-server`. Before Start, the owner may run `ssh cron rush-status`. |
| A phone says "That PIN does not match this game" | The PIN was mistyped. | Type 169 241, or scan the QR on the projector or in the slides. |
| A phone says "That nickname is taken in this game" | Someone else chose it. | Choose another nickname. |
| A phone says "Joining is closed: the game has stopped" | Joining is open only in Lobby and Running. | That student joins the next game. |
| A phone says "Too many tries from your network" | A rate limit that the whole classroom's address shares. | Wait a minute, then try again. It should not happen with one class. |
| After Stop: "counts not final: job-agent has sent no game start stamped Stop + 1 s or later", and Reveal stays grey | The cron server's starts after Stop have not arrived yet. | Wait. When they arrive, Reveal turns on, and the counts are still exact. If nothing changes for a few minutes, **Discard**, then New game. |
| "... A or B starts of this game were more than 900 ms late ..." | A start may count in the wrong second. | Play on. At Reveal the page shows both numbers and the late starts if the counts differ: a real server at work. Or Discard and play again. |
| On the admin page, the dot by the clock changes and the clock stops; the phones say "Reconnecting" or "Connection lost, retrying" | The app restarted. Windows starts it again within a few seconds. | Wait about 10 s. The game goes on, and the phones come back by themselves. |
| A phone lost its connection | It was offline for a moment. | Nothing: it catches up by itself in a few seconds (tested with 30 s in airplane mode). |

**Discard** ends the current game without results. It asks first and cannot be undone.

## During a game (from Start to Reveal)

- No deploys, no `ssh cron`, no login to 10.13.2.4, and no restart of any service. On 24 Nov a deploy
  made a start 0.9 s late, and at 1 s a start counts in the wrong second.
- The admin page may be on the projector: during a game it shows nothing about A, B and C.
- Until Reveal the clocks on the phones and on the admin page show hours and minutes only, and
  nobody sees which seconds are counted. That is on purpose: question 1 can't be worked out from
  a screen.

## After class

1. On the admin page, **Sign out**, then close the browser tab.
2. *(owner)* As administrator: `Stop-Service rush-tunnel`. This takes the site offline; the app
   keeps running.
3. *(owner)* The students' nicknames and answers get deleted after the presentation, as the design
   promises. Ask Claude to plan it.

## Tested on 28 November

- **Load:** 10 games with 60 phones each through Cloudflare. Every count was exact, and the phones
  heard each change within about 0.1 s.
- **Faults, each in the middle of a game:**
  - the cron server's job-agent stopped for 2 minutes;
  - the app's process ended;
  - a phone went offline for 30 s.

  Every game finished with exact counts.
