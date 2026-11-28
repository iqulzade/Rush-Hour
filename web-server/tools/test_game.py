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

With --restart-wait MINUTES the game stays Running until somebody has ended the app's process
and it is back (checked: within 10 s, the same game, the players still known).

Needs the app running and web-server/secrets/dev.env: the admin token, and the app
password for the recount from the stream. It prints no secret. Each game:
  1. a new game; the players join; both public streams are recorded;
  2. Start as soon as it is allowed (clock and watermark), play --seconds, Stop;
  3. the players answer near the model while a few try what the rules refuse;
  4. the 60 s deadline locks the game; Reveal once the counts are final.
Checks: Q1 log == model; the app's Q1 and Q2 equal a recount straight from the JOBS
stream (written here, not taken from the app); nothing about A, B, C reached a public
stream or endpoint between Start and Reveal; every refused action was refused; every
score follows the formula. Exit code 0 means every check of every game passed.
"""

import argparse
import asyncio
import json
import os
import random
import sys
import time
from pathlib import Path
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
NATS_URL = "nats://10.13.2.3:4222"
TLS = httpx.create_ssl_context()         # shared: making one per player takes 0.25 s each
RESTART_LIMIT_S = 10
PHONE_WAIT_S = 180                       # how long --phones waits for the phones in Lobby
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


class Recorder:
    """The (event, data) of every SSE message of `path`. Like a browser it connects again, with
    the last id, when the connection ends; `connects` counts the connections."""

    def __init__(self, client, path):
        self.client, self.path = client, path
        self.msgs, self.connects, self.last_id = [], 0, None

    async def run(self):
        while True:
            try:
                await self._listen()
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)

    async def _listen(self):
        headers = {"Last-Event-ID": self.last_id} if self.last_id else {}
        async with self.client.stream("GET", self.path, headers=headers,
                                      timeout=httpx.Timeout(10, read=None)) as response:
            if response.status_code != 200:
                return
            self.connects += 1
            event, data = "message", []
            async for line in response.aiter_lines():
                if line == "":
                    if data:
                        self.msgs.append((event, json.loads("\n".join(data))))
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

    async def post(self, path, body):
        return await self.http.post(path, json=body)

    async def join(self, pin):
        response = await self.post("/api/join", {"pin": pin, "nickname": self.nickname})
        if "set-cookie" in response.headers:     # kept by hand: a Secure cookie would not go
            self.http.headers["cookie"] = response.headers["set-cookie"].split(";")[0]
            self.http.cookies.clear()            # back over this machine's plain HTTP
        return response

    async def answer(self, question, value):
        response = await self.post("/api/answer", {"question": question, "value": value})
        if response.status_code == 200:
            self.sent[question] = value
        return response


async def quiet(_err):
    pass


async def recount(S, E):
    """(Q1, Q2) of [S, E) counted straight from the JOBS stream, by the plain stamps."""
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
    return len(second["a"] & second["b"]), sum(s in a_or_b for s in c_seconds)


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


async def probe(public, player, label, seen):
    """GET every public endpoint while A, B, C are secret; note anything that leaks."""
    for path, client in (("/api/state", public), ("/api/health", public),
                         ("/api/results", public), ("/api/me", player.http)):
        found = leaks((await client.get(path)).json())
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
    """Wait until the app stops answering (somebody ended its process) and is back."""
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
    took = time.monotonic() - answered
    rep.check(took <= RESTART_LIMIT_S, f"the app was back {took:.1f} s after its last answer (limit {RESTART_LIMIT_S} s)")
    rep.check((state["state"], state["game_id"], state["start_us"]) == ("running", start["game_id"], start["start_us"]),
              f"the same game {start['game_id']} runs on, with the same Start")
    known = await asyncio.gather(*(p.http.get("/api/me") for p in players))
    rep.check(all(r.status_code == 200 for r in known), f"all {len(players)} players are still known by their cookies")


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
        print(f"\n=== test game {number}: game {gid}, {args.players} players, {args.seconds} s ===")
        streams = {ch: Recorder(public, f"/stream/{ch}") for ch in ("live", "game")}
        recorders = [asyncio.create_task(r.run()) for r in streams.values()]
        players = [Player(args, f"g{gid}p{i:02d}") for i in range(args.players)]
        refused, seen = [], []            # (action, expected status, got); public leaks
        try:
            await asyncio.sleep(0.5)      # both recorders connected
            joined = await asyncio.gather(*(p.join(pin) for p in players))
            rep.check(all(r.status_code == 200 for r in joined), f"{len(players)} players joined with the PIN")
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
            await asyncio.sleep(1)
            late = Player(args, f"g{gid}late")
            r = await late.join(pin)
            rep.check(r.status_code == 200, "a player can still join while Running")
            players.append(late)
            refused.append(("answer while Running", 409, (await players[1].answer(1, 5)).status_code))
            await probe(public, players[0], "Running", seen)
            if args.restart_wait:
                await watch_restart(public, players, start, args.restart_wait, rep)
                await probe(public, players[0], "Running after the restart", seen)
            await asyncio.sleep(max(0, args.seconds - 1))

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
            status = await wait_for(admin, lambda s: s["counts_final"] or s["warning"], "final counts", 10)
            rep.check(status["counts_final"], "counts final within "
                      f"{(status['server_time_us'] - status['stop_us']) / US:.1f} s of Stop, no warning")

            status = await wait_for(admin, lambda s: s["state"] == "locked", "Locked", args.guess + 15)
            rep.check(status["deadline_us"] - status["stop_us"] == args.guess * US,
                      f"the deadline came {args.guess} s after Stop")
            refused.append(("an answer after the deadline", 409, (await players[1].answer(2, m2)).status_code))
            await probe(public, players[0], "Locked", seen)
            await wait_for(admin, lambda s: s["can"]["reveal"], "Reveal", 30)

            await admin.post("/api/admin/reveal")
            results = (await public.get("/api/results")).json()
            mine = [(await p.http.get("/api/me")).json() for p in players]
            status = (await admin.get("/api/admin/status")).json()
            await asyncio.sleep(1)                          # the Revealed message reaches the recorders
        finally:
            for task in recorders:
                task.cancel()
            await asyncio.gather(*recorders, return_exceptions=True)
            for p in players:
                await p.http.aclose()

    q1, q2 = results["q1"], results["q2"]
    rep.check(q1["log"] == q1["model"] == m1 and not q1["differs"],
              f"Q1: log {q1['log']} == model {q1['model']}")
    again = await recount(S, E)
    rep.check((q1["log"], q2["log"]) == again,
              f"the app's Q1 {q1['log']} and Q2 {q2['log']} equal a recount from the JOBS stream {again}")
    rep.info(f"Q2: log {q2['log']}, model expects {q2['expected']:.2f}")
    if results["late_stamps"] or results["missing"]:
        rep.info(f"late stamps {results['late_stamps']}, scheduled seconds with no start {results['missing']}")
    if status["late_warning"]:
        rep.info(f"warning: {status['late_warning']}: {status['late_starts']}")

    for channel, recorder in streams.items():
        msgs = recorder.msgs
        want = 2 if args.restart_wait else 1
        rep.check(recorder.connects == want, f"/stream/{channel}: {recorder.connects} connection(s) (expected {want})")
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

    wrong = [(what, want, got) for what, want, got in refused if want != got]
    rep.check(not wrong, f"all {len(refused)} refused actions were refused" + (f": {wrong}" if wrong else ""))

    bad = []
    for p, me in zip(players, mine):
        s1, s2 = score(p.sent.get(1), q1["log"], 1000), score(p.sent.get(2), q2["log"], 2000)
        got = me.get("score", {})
        if (got.get("score1"), got.get("score2"), got.get("total")) != (s1, s2, s1 + s2):
            bad.append(p.nickname)
    totals = [row["total"] for row in results["leaderboard"]]
    rep.check(not bad and totals == sorted(totals, reverse=True),
              f"all {len(players)} scores follow the formula; the top {len(totals)} are in order"
              + (f": wrong for {bad}" if bad else ""))
    ages = status["ingest"].get("event_age_ms")
    if ages:
        rep.info(f"event age (journal stamp to the app), last {ages['of_last']} starts: median "
                 f"{ages['median']:.1f} ms, p99 {ages['p99']:.1f} ms, max {ages['max']:.1f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--games", type=int, default=1)
    parser.add_argument("--players", type=int, default=30)
    parser.add_argument("--seconds", type=int, default=60, help="how long each game runs")
    parser.add_argument("--guess", type=int, default=60, help="the app's guessing time")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="players and streams")
    parser.add_argument("--public-host", help="the name players ask for, if it is not in --url")
    parser.add_argument("--admin-url", help="admin calls (default: --url)")
    parser.add_argument("--admin-host", help="the name admin calls ask for")
    parser.add_argument("--public-dns", action="store_true", help="look the name up at a public DNS server")
    parser.add_argument("--phones", type=int, default=0, metavar="N",
                        help="wait in Lobby until N real phones have joined (rehearsals)")
    parser.add_argument("--restart-wait", type=float, metavar="MINUTES",
                        help="stay Running until the app's process was ended and is back")
    args = parser.parse_args()
    if urlsplit(args.admin_url or args.url).hostname not in ("127.0.0.1", "localhost"):
        parser.error("admin calls carry the token, so they go to this machine only: use --admin-url")
    if args.public_dns:
        use_public_dns(urlsplit(args.url).hostname)
    load_secrets()
    rep = Report()
    for number in range(1, args.games + 1):
        asyncio.run(play(args, os.environ["RUSH_ADMIN_TOKEN"], number, rep))
    print("\nAll checks passed." if rep.failures == 0 else f"\n{rep.failures} check(s) FAILED.")
    return 1 if rep.failures else 0


if __name__ == "__main__":
    sys.exit(main())
