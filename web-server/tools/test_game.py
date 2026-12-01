"""Play full test games against the running app and check the rules (PASS/FAIL lines).

    web-server\\.venv\\Scripts\\python web-server\\tools\\test_game.py [--games 1] [--players 30]
                                                                        [--seconds 60] [--url URL]
The service rush-app answers only its two names, rush.baysarb.com and 127.0.0.1 (the admin
calls ask for 127.0.0.1 by themselves), so there:
    --public-host rush.baysarb.com
Through Cloudflare (players and streams online, admin calls on this machine):
    --url https://rush.baysarb.com --public-dns --admin-url http://127.0.0.1:8000
A rehearsal with real phones: --phones N keeps the game in Lobby until N phones have joined
(by the QR on the admin page's stage view, or the PIN), then it plays on with them.
A class's load (build step 6): --streams makes every player behave like the page on a phone
(it loads what the page loads, keeps both streams open and, like the page, connects again
after any error; each game says how many streams were cut and by what), and --arrive SECONDS
spreads their arrival, as a class scans the QR:
    --players 60 --streams --arrive 30

With --restart-wait MINUTES the game stays Running until somebody has ended the app's process
and it is back (checked: within 10 s, the same game, the players still known, every phone's
streams back within 40 s).
With --agent-outage the game expects a job-agent pause that was planned before it
(cron-server/agent-pause.sh SECONDS DELAY): Stop waits until the agent is down; the counts must
then wait with a warning, Reveal must be refused in Locked, and once the agent is back the
counts must be final within 60 s, and exact.
With more than one game, a table of them closes the run, with two checks over all of them:
Q1 log == model in every game, and C hit about a third of its runs.

Needs the app running and web-server/secrets/dev.env (or --secrets FILE): the admin token, and the app
password for the recount from the stream. It prints no secret. Each game:
  1. a new game; the players join; both public streams are recorded;
  2. Start as soon as it is allowed (clock and watermark), play --seconds, Stop;
  3. the players answer near the model while a few try what the rules refuse;
  4. the deadline, 30 s after Stop, locks the game; Reveal once the counts are final.
Checks: Q1 log == model; the app's Q1 and Q2 equal a recount straight from the JOBS
stream (written here, not taken from the app); nothing about A, B, C reached a public
stream or endpoint between Start and Reveal; every refused action was refused; every
score follows the formula. Exit code 0 means every check of every game passed.
"""

import argparse
import asyncio
import json
import math
import os
import random
import sys
import time
from collections import Counter
from fractions import Fraction
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

import httpx
import nats

WEB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WEB / "tools"), str(WEB / "nats"), str(WEB.parent / "shared")]
from check_starts import read_stream                               # noqa: E402
from game_model import q1 as model_q1, q2_expected as model_q2     # noqa: E402
from public_dns import use_public_dns                              # noqa: E402
from run_app import load_secrets                                   # noqa: E402

US = 1_000_000
NATS_URL = os.environ.get("NATS_URL", "nats://10.13.2.3:4222")   # the Docker demo: nats://127.0.0.1:4222
TLS = httpx.create_ssl_context()         # shared: making one per player takes 0.25 s each
RESTART_LIMIT_S = 10
PHONE_WAIT_S = 180                       # how long --phones waits for the phones in Lobby
PAGE_DATA = ("/api/state", "/api/me", "/api/schedule", "/api/starts")    # loaded as the page opens
DELAY_P99_MS = 1000                      # a phone hears of a state change this soon (p99)
BACK_LIMIT_S = 40                        # a phone's streams are back this soon after the app
OUTAGE_WAIT_S = 180                      # --agent-outage: how long Stop waits for the pause
FINAL_AFTER_S = 60                       # ... and the counts are final this soon after it ends
SECRET_KEYS = {"q1", "q2", "timeline", "meetings", "c_hits", "late_stamps", "missing",
               "late_starts", "late_warning", "leaderboard", "guesses", "score"}


class Report:
    def __init__(self):
        self.failures = 0

    def check(self, ok, text):
        print(("PASS  " if ok else "FAIL  ") + text)
        if not ok:
            self.failures += 1

    @staticmethod
    def info(text):
        print("      " + text)


def leaks(obj):
    """What in a public JSON payload would tell about A, B, C: a game event or a count."""
    if isinstance(obj, dict):
        if obj.get("type") == "event" and obj.get("kind") == "game":
            return f"an event of job {obj.get('job')}"
        if obj.get("type") in ("results", "counts", "model"):
            return f"a {obj['type']} message"
        for key, value in obj.items():
            if key in SECRET_KEYS:
                return f"the field {key!r}"
            found = leaks(value)
            if found:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = leaks(value)
            if found:
                return found
    return None


def retry_delay(attempt):
    """The page's wait before it opens a stream again (static/js/net.js): random between 1 s and
    min(30 s, 2 s * 2^attempt), so a class does not come back in one burst."""
    return 1 + random.random() * (min(30, 2 * 2 ** min(attempt, 5)) - 1)


class Recorder:
    """The (event, data) of every SSE message of `path`, and when each arrived (`at_us`). Like a
    browser it connects again, with the last id, whatever ended the connection: after
    wait(attempt) seconds, attempt counting the tries since the last good connection (0.5 s each
    by default; a phone waits as the page does). `connects` counts the connections,
    `connected_at` holds when each began, `ends` when and why each connection or try ended, and
    `heard_at` when the stream last sent anything, pings too (all time.monotonic()). A message
    that is not JSON is skipped, as the page skips it, and counted in `skipped`."""

    def __init__(self, client, path, wait=lambda attempt: 0.5):
        self.client, self.path, self.wait = client, path, wait
        self.msgs, self.at_us, self.connects, self.connected_at = [], [], 0, []
        self.ends, self.heard_at, self.skipped = [], None, 0
        self.last_id, self.attempt = None, 0
        self.ready = asyncio.Event()                  # set by the first message (the snapshot)

    async def run(self):
        while True:
            try:
                why = await self._listen()
            except Exception as exc:     # a browser connects again after any error; a TLS alert,
                why = f"{type(exc).__name__}: {exc}"[:100]     # say, comes as ssl.SSLError
            self.ends.append((time.monotonic(), why))
            await asyncio.sleep(self.wait(self.attempt))
            self.attempt += 1

    async def _listen(self):
        """One connection or try; returns why it ended, unless an error ended it."""
        headers = {"Last-Event-ID": self.last_id} if self.last_id else {}
        async with self.client.stream("GET", self.path, headers=headers,
                                      timeout=httpx.Timeout(10, read=None)) as response:
            if response.status_code != 200:
                return f"status {response.status_code}"
            self.connects += 1
            self.connected_at.append(time.monotonic())
            self.attempt = 0
            event, data = "message", []
            async for line in response.aiter_lines():
                self.heard_at = time.monotonic()
                if line == "":
                    if data:
                        self._keep(event, data)
                    event, data = "message", []
                elif not line.startswith(":"):              # ":" lines are keep-alive pings
                    name, _, value = line.partition(":")
                    value = value[1:] if value.startswith(" ") else value
                    if name == "event":
                        event = value
                    elif name == "data":
                        data.append(value)
                    elif name == "id":
                        self.last_id = value
        return "ended by the server"

    def _keep(self, event, data):
        try:
            payload = json.loads("\n".join(data))
        except ValueError:                                  # net.js handle() skips it too
            self.skipped += 1
            return
        self.msgs.append((event, payload))
        self.at_us.append(time.time_ns() // 1000)
        self.ready.set()


def client(url, host, **headers):
    """A client for `url` that asks for the name `host` (by default the one in the URL)."""
    if host:
        headers["Host"] = host
    return httpx.AsyncClient(base_url=url, headers=headers, timeout=10, verify=TLS)


class Player:
    def __init__(self, args, nickname):
        self.nickname = nickname
        self.http = client(args.url, args.public_host)
        self.sent = {}                                               # answers the server took
        self.answer_ms = []                                          # how long each answer took

    async def post(self, path, body):
        return await self.http.post(path, json=body)

    async def close(self):
        await self.http.aclose()

    async def join(self, pin):
        response = await self.post("/api/join", {"pin": pin, "nickname": self.nickname})
        if "set-cookie" in response.headers:     # kept by hand: a Secure cookie would not go
            self.http.headers["cookie"] = response.headers["set-cookie"].split(";")[0]
            self.http.cookies.clear()            # back over this machine's plain HTTP
        return response

    async def answer(self, question, value):
        began = time.monotonic()
        response = await self.post("/api/answer", {"question": question, "value": value})
        self.answer_ms.append((time.monotonic() - began) * 1000)
        if response.status_code == 200:
            self.sent[question] = value
        return response


class Phone(Player):
    """A player that behaves like the page on a phone (--streams): when it opens the page it
    loads what the page loads (PAGE_DATA) and opens /stream/live and /stream/game, which it
    keeps open and reconnects as the page does. It joins only once both streams have sent their
    first message, as a page has long opened them when somebody has typed a nickname."""

    def __init__(self, args, nickname):
        super().__init__(args, nickname)
        self.streams = {ch: Recorder(self.http, f"/stream/{ch}", wait=retry_delay) for ch in ("live", "game")}
        self.tasks, self.opened, self.opened_ms, self.listening = [], [], None, False

    async def open_page(self):
        began = time.monotonic()
        answers = await asyncio.gather(*(self.http.get(path) for path in PAGE_DATA))
        self.opened_ms = (time.monotonic() - began) * 1000
        self.opened = [r.status_code for r in answers]
        self.tasks = [asyncio.create_task(r.run()) for r in self.streams.values()]
        try:
            await asyncio.wait_for(asyncio.gather(*(r.ready.wait() for r in self.streams.values())), 15)
            self.listening = True
        except TimeoutError:
            self.listening = False

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await super().close()


async def quiet(_err):
    pass


async def recount(S, E):
    """(Q1, Q2, C runs) of [S, E) counted straight from the JOBS stream, by the plain stamps."""
    nc = await nats.connect(NATS_URL, user="app", password=os.environ["NATS_APP_PASSWORD"],
                            inbox_prefix="_INBOX_app", allow_reconnect=False, connect_timeout=5,
                            error_cb=quiet)
    try:
        msgs = await read_stream(nc.jetstream(), S - 10, durable="testgame")
    finally:
        await nc.close()
    starts = {p["id"]: p for subject, p, _ in msgs if subject.startswith("jobs.start.game.")}
    second = {"a": set(), "b": set()}
    c_seconds = []
    for p in starts.values():
        if S * US <= p["ts_us"] < E * US:
            if p["job"] == "c":
                c_seconds.append(p["ts_us"] // US)
            else:
                second[p["job"]].add(p["ts_us"] // US)
    a_or_b = second["a"] | second["b"]
    return len(second["a"] & second["b"]), sum(s in a_or_b for s in c_seconds), len(c_seconds)


async def wait_for(admin, test, what, timeout):
    """Poll the admin status until test(status) holds."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        status = (await admin.get("/api/admin/status")).json()
        if test(status):
            return status
        if loop.time() > end:
            raise SystemExit(f"gave up waiting for {what} after {timeout} s (state {status['state']})"
                             + (f": {status['start_refused']}" if status["start_refused"] else ""))
        await asyncio.sleep(0.5)


async def wait_for_phones(admin, joined, phones, gid, pin, rep):
    """Stay in Lobby until `phones` players more than the script's own `joined` are in: real
    phones. If they don't come, the game is discarded, so that the next run starts a new one
    (in this one the script's nicknames are taken)."""
    rep.info(f"Lobby: join game {gid} with {phones} phone(s), by the QR on the admin page's stage "
             f"view or the PIN {pin} (waiting up to {PHONE_WAIT_S} s)")
    try:
        status = await wait_for(admin, lambda s: s["players"] >= joined + phones,
                                f"{phones} phone(s) to join", PHONE_WAIT_S)
    except SystemExit:
        code = (await admin.post("/api/admin/discard")).status_code
        ended = "the game was discarded" if code == 200 else f"discarding the game was refused ({code})"
        raise SystemExit(f"{phones} phone(s) did not join game {gid} within {PHONE_WAIT_S} s: "
                         f"{ended}; run this again") from None
    rep.info(f"{status['players'] - joined} phone(s) joined")


def p99(values):
    return sorted(values)[min(len(values) - 1, int(0.99 * len(values)))]


def spread(values, unit="ms"):
    """'median 12 ms, p99 40 ms, max 55 ms', or 'none' for no values."""
    if not values:
        return "none"
    return f"median {median(values):.0f} {unit}, p99 {p99(values):.0f} {unit}, max {max(values):.0f} {unit}"


def seen_states(recorder, gid):
    """(index, state) of game `gid` as this stream told it: by each state message, and by each
    snapshot (with which a stream that opens, or opens again, begins)."""
    out = []
    for i, (event, d) in enumerate(recorder.msgs):
        state = d.get("state") if event == "snapshot" else d if event == "state" else None
        if isinstance(state, dict) and state.get("game_id") == gid:
            out.append((i, state.get("state")))
    return out


def stream_problem(recorder, gid):
    """What is wrong with one recorded stream of game `gid`, or None: it must tell the game's
    Start (running) and Reveal (revealed), nothing about A, B, C from the one to the other (a
    snapshot that tells Running is checked too), and only JSON."""
    states = seen_states(recorder, gid)
    i_run = next((i for i, s in states if s == "running"), None)
    i_rev = next((i for i, s in states if s == "revealed"), None)
    if i_run is None or i_rev is None:
        return "no Start or no Reveal"
    found = next((leaks(d) for _, d in recorder.msgs[i_run:i_rev] if leaks(d)), None)
    if found:
        return f"between them: {found}"
    return f"{recorder.skipped} message(s) that are not JSON" if recorder.skipped else None


def state_delays_us(recorder, gid):
    """How late each state message of game `gid` reached this stream (arrival - server time)."""
    return [at - d["server_time_us"] for (event, d), at in zip(recorder.msgs, recorder.at_us)
            if event == "state" and d.get("game_id") == gid and isinstance(d.get("server_time_us"), int)]


def stream_story(recorder, t0):
    """When a stream connected, when and why its connections or tries ended, and when it last
    heard anything, in seconds from t0 (time.monotonic(), Start): why a stream failed."""
    def at(t):
        return f"{t - t0:+.1f} s"
    story = [f"connected at {', '.join(map(at, recorder.connected_at))}" if recorder.connected_at
             else "never connected"]
    story += [f"ended at {at(t)}: {why}" for t, why in recorder.ends[:5]]
    if len(recorder.ends) > 5:
        story.append(f"{len(recorder.ends) - 5} more ends")
    story.append(f"last heard at {at(recorder.heard_at)}" if recorder.heard_at is not None else "heard nothing")
    return "; ".join(story)


def cuts(recorders):
    """How many of the phones' streams were cut, by what, and how many connected again."""
    cut = [r for r in recorders if r.ends]
    if not cut:
        return f"phone streams cut: none of {len(recorders)}"
    why = Counter(reason.split(":")[0] for r in cut for _, reason in r.ends)
    return (f"phone streams cut: {len(cut)} of {len(recorders)} ("
            + ", ".join(f"{kind} {n}" for kind, n in why.most_common())
            + f"); connected again: {sum(r.connects > 1 for r in recorders)}")


def came_back(recorder, down_at):
    """When the stream connected again after down_at (the app's last answer before it went
    down), or None: an earlier reconnect, for another reason, does not count."""
    return next((t for t in recorder.connected_at if t > down_at), None)


async def agent_down(admin, timeout):
    """Wait until the app no longer hears job-agent (no heartbeat for 5 s). False on timeout."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not (await admin.get("/api/admin/status")).json()["ingest"]["alive"]:
            return True
        await asyncio.sleep(0.5)
    return False


async def after_outage(admin, rep, refused):
    """In Locked during the planned job-agent pause: Reveal must be refused while the counts are
    not final; once job-agent is back, they must be final within FINAL_AFTER_S."""
    status = (await admin.get("/api/admin/status")).json()
    if status["counts_final"]:
        rep.check(False, "the counts were final already in Locked: the pause ended too early")
    else:
        r = await admin.post("/api/admin/reveal")
        refused.append(("Reveal while the counts are not final", 409, r.status_code))
        rep.check(not status["can"]["reveal"], "in Locked, before the counts are final, the admin page cannot reveal")
    await wait_for(admin, lambda s: s["ingest"]["alive"], "job-agent to come back", 600)
    back = time.monotonic()
    status = await wait_for(admin, lambda s: s["counts_final"], "the counts to be final after the pause", FINAL_AFTER_S)
    rep.check(status["counts_final"], f"the counts were final {time.monotonic() - back:.1f} s after job-agent "
                                      f"was back (limit {FINAL_AFTER_S} s)")


def third_range(n, tail=Fraction(1, 200)):
    """(lo, hi): the 99 % range of the hits of n C runs, if each hits a second with an A or B start
    with probability 1/3 (A and B fill 20 of every 60 seconds); each tail holds at most 0.5 %.
    By slot a run hits with 3/10 or 4/10, which makes the true range a little narrower."""
    p = Fraction(1, 3)
    probs = [math.comb(n, k) * p ** k * (1 - p) ** (n - k) for k in range(n + 1)]
    lo, below = 0, Fraction(0)
    while below + probs[lo] <= tail:
        below += probs[lo]
        lo += 1
    hi, above = n, Fraction(0)
    while above + probs[hi] <= tail:
        above += probs[hi]
        hi -= 1
    return lo, hi


def summary(games, rep):
    """The run's games in a table, and the two checks over all of them."""
    print("\n  game  seconds  Q1 model  Q1 log  C runs  C hits  Q2 expected")
    for g in games:
        print(f"  {g['game']:>4}  {g['seconds']:>7}  {g['q1_model']:>8}  {g['q1_log']:>6}  "
              f"{g['c_runs']:>6}  {g['c_hits']:>6}  {g['q2_expected']:>11.2f}")
    rep.check(all(g["q1_log"] == g["q1_model"] for g in games), f"Q1: log == model in all {len(games)} games")
    runs, hits = sum(g["c_runs"] for g in games), sum(g["c_hits"] for g in games)
    lo, hi = third_range(runs)
    rep.check(lo <= hits <= hi, f"C hit {hits} of its {runs} runs ({hits / runs if runs else 0:.0%}): "
                                f"inside the 99 % range of a third, {lo} to {hi}")


async def probe(public, player, label, seen):
    """GET every public endpoint while A, B, C are secret; note anything that leaks, and an
    answer that is not JSON, with its status (Cloudflare's rate rule answers 429 with a page)."""
    for path, client in (("/api/state", public), ("/api/health", public),
                         ("/api/results", public), ("/api/me", player.http)):
        r = await client.get(path)
        try:
            found = leaks(r.json())
        except ValueError:
            found = f"no JSON (status {r.status_code})"
        if found:
            seen.append(f"{label} {path}: {found}")


async def state_or_none(public):
    """The public state, or None while the app does not answer."""
    try:
        r = await public.get("/api/state", timeout=1)
        return r.json() if r.status_code == 200 else None
    except httpx.HTTPError:
        return None


async def watch_restart(public, players, start, minutes, rep):
    """Wait until the app stops answering (somebody ended its process) and is back. Returns its
    last answer before it went down and when it was back (time.monotonic()), or None if nobody
    ended it."""
    rep.info(f"Running: END THE APP'S PROCESS NOW (waiting up to {minutes:g} min)")
    answered = time.monotonic()
    end = answered + 60 * minutes
    while await state_or_none(public):
        answered = time.monotonic()
        if answered > end:
            rep.check(False, f"nobody ended the app's process in {minutes:g} min")
            return
        await asyncio.sleep(0.2)
    rep.info("the app is down ...")
    while not (state := await state_or_none(public)):
        if time.monotonic() > answered + 120:
            raise SystemExit("the app did not come back in 120 s; its game is still Running")
        await asyncio.sleep(0.1)
    back = time.monotonic()
    took = back - answered
    rep.check(took <= RESTART_LIMIT_S, f"the app was back {took:.1f} s after its last answer (limit {RESTART_LIMIT_S} s)")
    rep.check((state["state"], state["game_id"], state["start_us"]) == ("running", start["game_id"], start["start_us"]),
              f"the same game {start['game_id']} runs on, with the same Start")
    known = await asyncio.gather(*(p.http.get("/api/me") for p in players))
    ok = all(r.status_code == 200 for r in known)
    codes = sorted(Counter(r.status_code for r in known).items())
    rep.check(ok, f"all {len(players)} players are still known by their cookies"
              + ("" if ok else ": " + ", ".join(f"{code} x {n}" for code, n in codes)))
    return answered, back


def best_first(board):
    """The results' list in order: points down, and with the same points the earlier time after
    Stop first (`answered_s`; no answer last)."""
    def key(row):
        return -row["total"], math.inf if row["answered_s"] is None else row["answered_s"]
    return all(key(a) <= key(b) for a, b in zip(board, board[1:]))


def score(answer, actual, top):
    return 0 if answer is None else max(0, top - top // 10 * abs(answer - actual))


async def play(args, token, number, rep):
    rnd = random.Random()
    async with client(args.admin_url or args.url, args.admin_host,
                      Authorization=f"Bearer {token}") as admin, \
               client(args.url, args.public_host) as public:
        status = (await admin.get("/api/admin/status")).json()
        if status["state"] in ("revealed", "discarded"):
            status = (await admin.post("/api/admin/new-game")).json()
        if status["state"] != "lobby":
            raise SystemExit(f"game {status['game_id']} is {status['state']}: finish it, or end it "
                             f"with POST /api/admin/discard, then run this again")
        gid, pin = status["game_id"], status["pin"]
        print(f"\n=== test game {number}: game {gid}, {args.players} {'phones' if args.streams else 'players'}, "
              f"{args.seconds} s ===")
        streams = {ch: Recorder(public, f"/stream/{ch}") for ch in ("live", "game")}
        recorders = [asyncio.create_task(r.run()) for r in streams.values()]
        players = [(Phone if args.streams else Player)(args, f"g{gid}p{i:02d}") for i in range(args.players)]
        phones = [p for p in players if isinstance(p, Phone)]
        refused, seen = [], []            # (action, expected status, got); public leaks
        restart = None                    # (its last answer, back) with --restart-wait
        t_start = time.monotonic()        # Start, for the story of a stream that failed
        try:
            await asyncio.sleep(0.5)      # both recorders connected

            async def arrive(p):          # over --arrive seconds, as a class scans the QR
                await asyncio.sleep(rnd.uniform(0, args.arrive))
                if isinstance(p, Phone):
                    await p.open_page()
                return await p.join(pin)

            joined = await asyncio.gather(*(arrive(p) for p in players))
            rep.check(all(r.status_code == 200 for r in joined), f"{len(players)} players joined with the PIN")
            if phones:
                rep.check(all(code == 200 for p in phones for code in p.opened) and all(p.listening for p in phones),
                          f"every phone loaded what the page loads ({', '.join(PAGE_DATA)}) and listened on "
                          f"both streams before it joined")
                rep.info("the page's data, per phone: " + spread([p.opened_ms for p in phones]))
            wrong = f"{(int(pin) + 1) % 10**6:06d}"
            r = await public.post("/api/join", json={"pin": wrong, "nickname": f"g{gid}wrong"})
            refused.append(("join with a wrong PIN", 403, r.status_code))
            refused.append(("answer in Lobby", 409, (await players[0].answer(1, 5)).status_code))
            if args.phones:
                await wait_for_phones(admin, len(players), args.phones, gid, pin, rep)

            status = await wait_for(admin, lambda s: s["can"]["start"], "Start to be allowed", 140)
            rep.info(f"clock offset {status['clock']['offset_ms']:+.3f} ms "
                     f"(limit {status['clock']['limit_ms']} ms), watermark "
                     f"{status['watermark_lag_s']:.1f} s old (limit 10 s)")
            start = (await admin.post("/api/admin/start")).json()
            t_start = time.monotonic()
            await asyncio.sleep(1)
            late = Player(args, f"g{gid}late")
            r = await late.join(pin)
            rep.check(r.status_code == 200, "a player can still join while Running")
            players.append(late)
            refused.append(("answer while Running", 409, (await players[1].answer(1, 5)).status_code))
            await probe(public, players[0], "Running", seen)
            if args.restart_wait:
                restart = await watch_restart(public, players, start, args.restart_wait, rep)
                await probe(public, players[0], "Running after the restart", seen)
            await asyncio.sleep(max(0, args.seconds - 1))
            down = args.agent_outage and await agent_down(admin, OUTAGE_WAIT_S)
            if args.agent_outage:
                rep.check(down, "job-agent was down at Stop (the planned pause)")

            stop = (await admin.post("/api/admin/stop")).json()
            S, E = stop["window"]
            r = await public.post("/api/join", json={"pin": pin, "nickname": f"g{gid}after"})
            refused.append(("join after Stop", 409, r.status_code))
            rep.check(S == start["start_us"] // US + 1 and E == stop["stop_us"] // US,
                      f"window [S, E) = {E - S} s: from the second after Start to the second of Stop")
            m1, m2 = model_q1(S, E), round(model_q2(S, E))

            async def guess(i, p):
                if i == 0:
                    return                                   # one player never answers
                await p.answer(1, max(0, m1 + rnd.choice((-2, -1, 0, 0, 0, 1, 2))))
                if i % 7 != 1:                               # some answer only question 1
                    await p.answer(2, max(0, m2 + rnd.randint(-3, 3)))

            await asyncio.gather(*(guess(i, p) for i, p in enumerate(players)))
            meant = [set() if i == 0 else ({1} if i % 7 == 1 else {1, 2}) for i in range(len(players))]
            rep.check(all(set(p.sent) == m for p, m in zip(players, meant)),
                      f"every answer was taken ({sum(len(m) for m in meant)} answers)")
            r = await players[2].answer(1, 0)
            refused.append(("a second answer to the same question", 409, r.status_code))
            for bad in (-1, 10000, 5.5, "7", True):
                r = await players[1].post("/api/answer", {"question": 2, "value": bad})
                refused.append((f"the answer {bad!r}", 422, r.status_code))
            await probe(public, players[0], "Guessing", seen)
            if down:
                status = await wait_for(admin, lambda s: s["counts_final"] or s["warning"], "the counts' warning", 15)
                rep.check(not status["counts_final"] and bool(status["warning"]),
                          f"with job-agent down the counts are not final, and the admin status says so: {status['warning']}")
            else:
                status = await wait_for(admin, lambda s: s["counts_final"] or s["warning"], "final counts", 10)
                rep.check(status["counts_final"], "counts final within "
                          f"{(status['server_time_us'] - status['stop_us']) / US:.1f} s of Stop, no warning")

            status = await wait_for(admin, lambda s: s["state"] == "locked", "Locked", args.guess + 15)
            rep.check(status["deadline_us"] - status["stop_us"] == args.guess * US,
                      f"the deadline came {args.guess} s after Stop")
            refused.append(("an answer after the deadline", 409, (await players[1].answer(2, m2)).status_code))
            await probe(public, players[0], "Locked", seen)
            if down:
                await after_outage(admin, rep, refused)
            await wait_for(admin, lambda s: s["can"]["reveal"], "Reveal", 30)

            await admin.post("/api/admin/reveal")
            results = (await public.get("/api/results")).json()
            if phones:                                      # a phone's results view loads them
                loads = await asyncio.gather(*(p.http.get("/api/results") for p in phones))
                rep.check(all(r.status_code == 200 for r in loads), f"all {len(phones)} phones loaded the results")
            mine = [(await p.http.get("/api/me")).json() for p in players]
            status = (await admin.get("/api/admin/status")).json()
            await asyncio.sleep(1)                          # the Revealed message reaches the recorders
        finally:
            for task in recorders:
                task.cancel()
            await asyncio.gather(*recorders, return_exceptions=True)
            await asyncio.gather(*(p.close() for p in players))

    q1, q2 = results["q1"], results["q2"]
    rep.check(q1["log"] == q1["model"] == m1 and not q1["differs"],
              f"Q1: log {q1['log']} == model {q1['model']}")
    again = await recount(S, E)
    rep.check((q1["log"], q2["log"]) == again[:2],
              f"the app's Q1 {q1['log']} and Q2 {q2['log']} equal a recount from the JOBS stream {again[:2]}")
    rep.info(f"Q2: log {q2['log']}, model expects {q2['expected']:.2f}")
    if results["late_stamps"] or results["missing"]:
        rep.info(f"late stamps {results['late_stamps']}, scheduled seconds with no start {results['missing']}")
    if status["late_warning"]:
        rep.info(f"warning: {status['late_warning']}: {status['late_starts']}")

    for channel, recorder in streams.items():
        msgs = recorder.msgs
        want = 2 if args.restart_wait else 1
        rep.check(recorder.connects == want, f"/stream/{channel}: {recorder.connects} connection(s) (expected {want})"
                  + ("" if recorder.connects == want else f": {stream_story(recorder, t_start)}"))
        states = [(i, d.get("state")) for i, (event, d) in enumerate(msgs)
                  if event == "state" and d.get("game_id") == gid]
        i_run = next((i for i, s in states if s == "running"), None)
        i_rev = next((i for i, s in states if s == "revealed"), None)
        if i_run is None or i_rev is None:
            rep.check(False, f"/stream/{channel} carried the Start and Reveal messages")
            continue
        during = msgs[i_run + 1:i_rev]
        found = [leaks(d) for _, d in during if leaks(d)]
        before = sum(d.get("kind") == "game" for _, d in msgs[:i_run])
        rep.check(not found, f"/stream/{channel}: {len(during)} messages between Start and Reveal, "
                             f"none about A, B, C" + (f" ({before} A/B/C events before Start)"
                                                     if channel == "live" else "")
                  + (f": {found[:3]}" if found else ""))
    rep.check(not seen, "public endpoints in Running, Guessing and Locked showed nothing about A, B, C"
              + (f": {seen[:3]}" if seen else ""))
    if phones:
        bad = [f"{p.nickname} {ch}: {problem} ({stream_story(r, t_start)})" for p in phones
               for ch, r in p.streams.items() if (problem := stream_problem(r, gid))]
        rep.check(not bad, f"all {2 * len(phones)} phone streams carried the Start and the Reveal, and nothing "
                           f"about A, B, C between them" + (f": {bad[:3]}" if bad else ""))
        rep.info(cuts([r for p in phones for r in p.streams.values()]))
        delays = [d / 1000 for p in phones for r in p.streams.values() for d in state_delays_us(r, gid)]
        rep.check(bool(delays) and p99(delays) <= DELAY_P99_MS,
                  f"the phones heard of each change of state: {spread(delays)} (p99 limit {DELAY_P99_MS} ms)")
        if restart is not None:
            down_at, back = restart
            again_at = [t - back for p in phones for r in p.streams.values()
                        if (t := came_back(r, down_at)) is not None]
            rep.check(len(again_at) == 2 * len(phones) and max(again_at) <= BACK_LIMIT_S,
                      f"{len(again_at)} of {2 * len(phones)} phone streams came back after the restart, the last "
                      f"{max(again_at, default=0):.1f} s after the app (limit {BACK_LIMIT_S} s)")
    rep.info("answers: " + spread([ms for p in players for ms in p.answer_ms]))

    wrong = [(what, want, got) for what, want, got in refused if want != got]
    rep.check(not wrong, f"all {len(refused)} refused actions were refused" + (f": {wrong}" if wrong else ""))

    bad = []
    for p, me in zip(players, mine):
        s1, s2 = score(p.sent.get(1), q1["log"], 1000), score(p.sent.get(2), q2["log"], 2000)
        got = me.get("score", {})
        if (got.get("score1"), got.get("score2"), got.get("total")) != (s1, s2, s1 + s2):
            bad.append(p.nickname)
    board = results["leaderboard"]
    rep.check(not bad and len(board) == status["players"] and best_first(board),
              f"all {len(players)} scores follow the formula; all {len(board)} of {status['players']} players "
              f"are listed, best first" + (f": wrong for {bad}" if bad else ""))
    ages = status["ingest"].get("event_age_ms")
    if ages:
        rep.info(f"event age (journal stamp to the app), last {ages['of_last']} starts: median "
                 f"{ages['median']:.1f} ms, p99 {ages['p99']:.1f} ms, max {ages['max']:.1f} ms")
    return {"game": gid, "seconds": E - S, "q1_model": q1["model"], "q1_log": q1["log"],
            "c_runs": again[2], "c_hits": again[1], "q2_expected": q2["expected"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--games", type=int, default=1)
    parser.add_argument("--players", type=int, default=30)
    parser.add_argument("--seconds", type=int, default=60, help="how long each game runs")
    parser.add_argument("--guess", type=int, default=30, help="the app's guessing time")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="players and streams")
    parser.add_argument("--public-host", help="the name players ask for, if it is not in --url")
    parser.add_argument("--admin-url", help="admin calls (default: --url)")
    parser.add_argument("--admin-host", help="the name admin calls ask for")
    parser.add_argument("--public-dns", action="store_true", help="look the name up at a public DNS server")
    parser.add_argument("--phones", type=int, default=0, metavar="N",
                        help="wait in Lobby until N real phones have joined (rehearsals)")
    parser.add_argument("--restart-wait", type=float, metavar="MINUTES",
                        help="stay Running until the app's process was ended and is back")
    parser.add_argument("--streams", action="store_true",
                        help="every player behaves like a phone: the page's data and both streams")
    parser.add_argument("--arrive", type=float, default=0, metavar="SECONDS",
                        help="the players arrive over this many seconds, as a class scans the QR")
    parser.add_argument("--secrets", type=Path, default=WEB / "secrets" / "dev.env", metavar="FILE",
                        help="the KEY=value file with the admin token and the NATS app password")
    parser.add_argument("--agent-outage", action="store_true",
                        help="a job-agent pause is planned (cron-server/agent-pause.sh SECONDS DELAY)")
    args = parser.parse_args()
    if urlsplit(args.admin_url or args.url).hostname not in ("127.0.0.1", "localhost"):
        parser.error("admin calls carry the token, so they go to this machine only: use --admin-url")
    if args.public_dns:
        use_public_dns(urlsplit(args.url).hostname)
    load_secrets(args.secrets)
    rep = Report()
    games = [asyncio.run(play(args, os.environ["RUSH_ADMIN_TOKEN"], n, rep)) for n in range(1, args.games + 1)]
    if len(games) > 1:
        summary(games, rep)
    print("\nAll checks passed." if rep.failures == 0 else f"\n{rep.failures} check(s) FAILED.")
    return 1 if rep.failures else 0


if __name__ == "__main__":
    sys.exit(main())
