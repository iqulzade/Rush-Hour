"""The test and check tools: the admin token never leaves this machine, and only the game's
names are looked up at a public DNS server."""

import asyncio
import itertools
import math
import socket
import ssl
import struct
import sys
from fractions import Fraction
from types import SimpleNamespace

import httpx
import pytest

import load_page
import public_dns
import test_game as tool
from check_online import Report


@pytest.mark.parametrize("args", [
    ["--url", "https://rush.baysarb.com"],                                   # admin calls would follow --url
    ["--url", "https://rush.baysarb.com", "--admin-url", "https://rush-admin.baysarb.com"],
    ["--admin-url", "http://10.13.2.3:8000"],
    ["--admin-url", "http://127.0.0.1.evil.test"],
])
def test_the_admin_token_goes_to_this_machine_only(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["test_game.py", *args])
    monkeypatch.setattr(tool, "load_secrets", lambda: pytest.fail("secrets were loaded"))
    monkeypatch.setattr(tool, "use_public_dns", lambda *names: pytest.fail("names were looked up"))
    with pytest.raises(SystemExit):
        tool.main()


def test_only_the_given_names_are_looked_up_publicly(monkeypatch):
    calls = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: calls.append(host) or [])
    monkeypatch.setattr(public_dns, "lookup", lambda name: ["203.0.113.5", "203.0.113.6"])
    assert public_dns.use_public_dns("rush.test") == {"rush.test": "203.0.113.5"}
    for host in ("rush.test", b"rush.test", "127.0.0.1", "other.test"):
        socket.getaddrinfo(host, 443)
    assert calls == ["203.0.113.5", "203.0.113.5", "127.0.0.1", "other.test"]


def test_a_name_without_a_public_address_stops_the_check(monkeypatch):
    monkeypatch.setattr(public_dns, "lookup", lambda name: [])
    with pytest.raises(SystemExit):
        public_dns.use_public_dns("rush.test")


def dns_answer(code=0, records=()):
    """A DNS answer about rush.test: the records are (type, data), all named by a pointer."""
    head = bytes([0x12, 0x34, 0x81, 0x80 | code, 0, 1, 0, len(records), 0, 0, 0, 0])
    body = b"".join(b"\xc0\x0c" + struct.pack("!2HIH", kind, 1, 60, len(data)) + data for kind, data in records)
    return head + b"\x04rush\x04test\0\0\x01\0\x01" + body


def test_the_dns_question_and_its_answers():
    assert public_dns.question("rush.test", 0x1234) ==         b"\x12\x34\x01\0\0\x01\0\0\0\0\0\0\x04rush\x04test\0\0\x01\0\x01"
    cname = (5, b"\x01x\xc0\x0c")
    two = dns_answer(records=[cname, (1, bytes([203, 0, 113, 5])), (1, bytes([203, 0, 113, 6]))])
    assert public_dns.addresses(two) == ["203.0.113.5", "203.0.113.6"]
    assert public_dns.addresses(dns_answer(records=[cname])) == []
    assert public_dns.addresses(dns_answer(code=3)) == []            # the name does not exist
    with pytest.raises(OSError):
        public_dns.addresses(dns_answer(code=2))                     # the server failed


def test_an_answer_to_another_question_is_not_taken(monkeypatch):
    class Socket:
        answers = [b"\x99\x99" + dns_answer(records=[(1, b"\x01\x01\x01\x01")])[2:], TimeoutError(),
                   dns_answer(records=[(1, bytes([203, 0, 113, 5]))])]
        sent = 0

        def __init__(self, *args): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def settimeout(self, seconds): pass
        def connect(self, address): assert address == ("1.1.1.1", 53)

        def send(self, message):
            Socket.sent += 1

        def recv(self, size):
            answer = Socket.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr(socket, "socket", Socket)
    monkeypatch.setattr(public_dns.random, "randrange", lambda n: 0x1234)
    assert public_dns.lookup("rush.test") == ["203.0.113.5"] and Socket.sent == 3
    Socket.answers = [TimeoutError()] * 3
    with pytest.raises(OSError):
        public_dns.lookup("rush.test")


# ---- test_game: what a killed app does to a game --------------------------------------------

def test_the_recorder_connects_again_with_its_last_id():
    asked = []

    async def answer(request):
        asked.append(request.headers.get("last-event-id"))
        if len(asked) == 2:
            return httpx.Response(503)                       # still starting

        async def body():
            yield b': ping\n\nid: run-7\nevent: state\ndata: {"n": 1}\n\n'
            if len(asked) == 1:
                raise httpx.ReadError("the app is gone")
            await asyncio.sleep(60)
        return httpx.Response(200, content=body())

    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://rush.test")
        recorder = tool.Recorder(client, "/stream/live")
        task = asyncio.create_task(recorder.run())
        for _ in range(200):
            await asyncio.sleep(0.02)
            if len(recorder.msgs) == 2:
                break
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return recorder

    recorder = asyncio.run(scenario())
    assert asked == [None, "run-7", "run-7"]
    assert recorder.connects == 2 and recorder.msgs == [("state", {"n": 1})] * 2


RUNNING = {"state": "running", "game_id": 4, "start_us": 1_795_000_000_000_000}


class Known:
    def __init__(self, status):
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(status)),
                                      base_url="http://rush.test")


def watch(monkeypatch, states, players=(), minutes=1.0):
    states = iter(states)

    async def state(public):
        return next(states)

    monkeypatch.setattr(tool, "state_or_none", state)
    rep = tool.Report()
    asyncio.run(tool.watch_restart(None, list(players), RUNNING, minutes, rep))
    return rep.failures


@pytest.mark.parametrize("back, players, failures", [
    (RUNNING, [200, 200], 0),
    ({**RUNNING, "state": "lobby"}, [200], 1),               # the game was lost
    ({**RUNNING, "game_id": 5}, [200], 1),                   # another game
    ({**RUNNING, "start_us": None}, [200], 1),               # the Start was lost
    (RUNNING, [200, 401], 1),                                # a player was forgotten
])
def test_the_restart_check_sees_what_got_lost(monkeypatch, back, players, failures):
    states = [RUNNING, RUNNING, None, None, back]
    assert watch(monkeypatch, states, map(Known, players)) == failures


def test_the_restart_check_names_the_answers_it_got_for_players_not_known(monkeypatch, capsys):
    """28 Nov, game 36: right after the restart Cloudflare's rate rule answered for the app."""
    assert watch(monkeypatch, [RUNNING, RUNNING, None, None, RUNNING], map(Known, [200, 429, 200])) == 1
    assert "all 3 players are still known by their cookies: 200 x 2, 429 x 1" in capsys.readouterr().out


def test_the_probe_notes_an_answer_that_is_not_json_instead_of_crashing():
    def answer(request):
        if request.url.path == "/api/me":
            return httpx.Response(429, text="<!DOCTYPE html><title>rate limited</title>")
        return httpx.Response(200, json={"type": "state", "state": "running"})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://rush.test") as client:
            seen = []
            await tool.probe(client, SimpleNamespace(http=client), "Running", seen)
            return seen

    assert asyncio.run(scenario()) == ["Running /api/me: no JSON (status 429)"]


def test_the_restart_check_needs_a_restart_and_a_quick_one(monkeypatch):
    assert watch(monkeypatch, [RUNNING] * 3, minutes=0) == 1             # nobody ended it
    monkeypatch.setattr(tool, "RESTART_LIMIT_S", 0.05)
    assert watch(monkeypatch, [None, None, None, RUNNING]) == 1          # back after 0.1 s or more


def test_no_answer_is_no_state():
    def answer(request):
        if request.url.path != "/api/state":
            return httpx.Response(500)
        if answers[0] is None:
            raise httpx.ConnectError("refused")
        return httpx.Response(answers[0], json=RUNNING)

    async def ask():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://rush.test") as client:
            return await tool.state_or_none(client)

    for answers, want in (([None], None), ([503], None), ([200], RUNNING)):
        assert asyncio.run(ask()) == want


# ---- test_game: a rehearsal waits for real phones --------------------------------------------

class Lobby:
    """The admin calls of a game in Lobby with the given player counts, one per status."""

    def __init__(self, counts):
        self.counts, self.posted = iter(counts), []

    async def get(self, path):
        return httpx.Response(200, json={"state": "lobby", "players": next(self.counts), "start_refused": None})

    async def post(self, path):
        self.posted.append(path)
        return httpx.Response(200, json={})


def test_the_game_waits_in_lobby_until_the_phones_are_in(capsys):
    lobby = Lobby([30, 30, 31])
    asyncio.run(tool.wait_for_phones(lobby, 30, 1, 7, "048213", tool.Report()))
    assert lobby.posted == [] and "1 phone(s) joined" in capsys.readouterr().out
    with pytest.raises(StopIteration):
        next(lobby.counts)                                   # it asked until the phone was in


def test_without_the_phones_the_game_is_discarded_so_a_new_run_starts_anew(monkeypatch):
    monkeypatch.setattr(tool, "PHONE_WAIT_S", 0.6)
    lobby = Lobby(itertools.repeat(30))
    with pytest.raises(SystemExit, match="the game was discarded"):
        asyncio.run(tool.wait_for_phones(lobby, 30, 1, 7, "048213", tool.Report()))
    assert lobby.posted == ["/api/admin/discard"]


# ---- test_game: a class's load (build step 6) --------------------------------------------------

def test_a_phone_waits_as_the_page_does(monkeypatch):
    monkeypatch.setattr(tool.random, "random", lambda: 0.0)
    assert [tool.retry_delay(a) for a in (0, 3, 9)] == [1, 1, 1]
    monkeypatch.setattr(tool.random, "random", lambda: 1.0)
    assert [tool.retry_delay(a) for a in (0, 1, 2, 3, 4, 50)] == [2, 4, 8, 16, 30, 30]     # net.js


def test_the_recorder_waits_longer_after_each_failed_try():
    tries, waits = [], []

    async def answer(request):
        tries.append(request.url.path)
        if len(tries) <= 2:
            return httpx.Response(503)                       # still starting
        return httpx.Response(200, content=b'id: run-1\nevent: state\ndata: {"n": 1}\n\n')

    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://rush.test")
        recorder = tool.Recorder(client, "/stream/game", wait=lambda attempt: waits.append(attempt) or 0.01)
        task = asyncio.create_task(recorder.run())
        await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return recorder

    recorder = asyncio.run(scenario())
    assert waits[:4] == [0, 1, 0, 0]                         # longer after each failure, from 0 once in
    assert recorder.connects >= 2 and len(recorder.connected_at) == recorder.connects
    assert len(recorder.at_us) == len(recorder.msgs) and recorder.msgs[0] == ("state", {"n": 1})


def record(answer, until):
    """Run a Recorder of /stream/live on fake answers until until(recorder) holds (4 s at most)."""
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://rush.test") as client:
            recorder = tool.Recorder(client, "/stream/live", wait=lambda attempt: 0.01)
            task = asyncio.create_task(recorder.run())
            for _ in range(200):
                await asyncio.sleep(0.02)
                if until(recorder):
                    break
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return recorder
    return asyncio.run(scenario())


@pytest.mark.parametrize("error", [
    httpx.ReadError("the connection was cut"),
    ssl.SSLError(1, "[SSL: DECRYPTION_FAILED_OR_BAD_RECORD_MAC] decryption failed or bad record mac"),
    ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host"),
])
def test_the_recorder_connects_again_after_any_error_as_a_browser_does(error):
    """A TLS alert reaches the tool as ssl.SSLError, no httpx error, and it ended the recorder for
    good: most likely why one phone stream each went silent in games 16 and 20 (28 Nov). A browser
    connects again after any of these."""
    asked = []

    async def answer(request):
        asked.append(request.headers.get("last-event-id"))

        async def body():
            yield b'id: run-3\nevent: state\ndata: {"n": 1}\n\n'
            if len(asked) == 1:
                raise error                                  # the first connection breaks
            await asyncio.sleep(60)
        return httpx.Response(200, content=body())

    recorder = record(answer, until=lambda r: len(r.msgs) == 2)
    assert asked == [None, "run-3"] and recorder.connects == 2
    assert recorder.msgs == [("state", {"n": 1})] * 2
    assert [why.split(":")[0] for _, why in recorder.ends] == [type(error).__name__]


def test_a_message_that_is_not_json_is_skipped_as_the_page_does():
    async def answer(request):
        async def body():
            yield b'event: state\ndata: {"n": \n\nevent: state\ndata: {"n": 2}\n\n'
            await asyncio.sleep(60)
        return httpx.Response(200, content=body())

    recorder = record(answer, until=lambda r: r.msgs)
    assert recorder.msgs == [("state", {"n": 2})] and recorder.skipped == 1
    assert recorder.connects == 1 and recorder.ends == []                 # the stream went on
    game = recorded(GAME)
    game.skipped = 1
    assert tool.stream_problem(game, 7) == "1 message(s) that are not JSON"


def test_the_recorder_keeps_why_each_connection_or_try_ended():
    tries = []

    async def answer(request):
        tries.append(request.url.path)
        if len(tries) == 1:
            return httpx.Response(429)                       # e.g. Cloudflare's rate rule
        if len(tries) == 2:                                  # one message, then the server ends it
            return httpx.Response(200, content=b'id: run-1\nevent: state\ndata: {"n": 1}\n\n')

        async def body():
            yield b": ping\n\n"
            await asyncio.sleep(60)
        return httpx.Response(200, content=body())

    recorder = record(answer, until=lambda r: r.connects == 2 and r.heard_at and r.heard_at >= r.connected_at[1])
    assert [why for _, why in recorder.ends] == ["status 429", "ended by the server"]
    assert recorder.msgs == [("state", {"n": 1})]                         # a ping is heard, not kept


def test_a_cut_stream_tells_its_story_and_each_game_counts_the_cuts():
    cut = tool.Recorder(None, "/stream/live")
    cut.connected_at, cut.connects = [97.6, 151.1], 2
    cut.ends, cut.heard_at = [(150.3, "SSLError: [SSL] bad record mac")], 152.1
    assert tool.stream_story(cut, 100.0) == ("connected at -2.4 s, +51.1 s; ended at +50.3 s: "
                                             "SSLError: [SSL] bad record mac; last heard at +52.1 s")
    quiet = tool.Recorder(None, "/stream/game")
    quiet.connected_at, quiet.connects, quiet.heard_at = [98.1], 1, 120.4
    assert tool.stream_story(quiet, 100.0) == "connected at -1.9 s; last heard at +20.4 s"
    assert tool.stream_story(tool.Recorder(None, "/stream/game"), 100.0) == "never connected; heard nothing"
    fine = tool.Recorder(None, "/stream/game")
    fine.connected_at, fine.connects = [98.1], 1
    assert tool.cuts([fine, fine]) == "phone streams cut: none of 2"
    refused = tool.Recorder(None, "/stream/game")
    refused.connected_at, refused.connects = [98.1], 1
    refused.ends = [(130.0, "RemoteProtocolError: peer closed"), (131.5, "status 429"), (135.0, "status 429")]
    assert tool.cuts([cut, quiet, fine, refused]) == ("phone streams cut: 2 of 4 (status 429 2, SSLError 1, "
                                                      "RemoteProtocolError 1); connected again: 1")


def test_after_a_restart_a_stream_counts_its_first_connection_after_the_app_went_down():
    recorder = tool.Recorder(None, "/stream/game")
    recorder.connected_at = [10.0, 40.0, 75.0, 90.0]         # cut at 40 s for another reason; the app went down at 70 s
    assert tool.came_back(recorder, 70.0) == 75.0
    assert tool.came_back(recorder, 95.0) is None


def test_a_phone_opens_the_page_as_the_page_does():
    asked = []

    def answer(request):
        asked.append(request.url.path)
        if request.url.path.startswith("/stream/"):
            return httpx.Response(200, content=b'event: snapshot\ndata: {"type": "snapshot"}\n\n')
        return httpx.Response(200, json={})

    async def scenario():
        phone = tool.Phone(SimpleNamespace(url="http://rush.test", public_host=None), "p01")
        await phone.http.aclose()
        phone.http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://rush.test")
        for recorder in phone.streams.values():
            recorder.client = phone.http
        await phone.open_page()
        await asyncio.sleep(0.2)
        await phone.close()
        return phone

    phone = asyncio.run(scenario())
    assert phone.opened == [200] * 4 and phone.opened_ms is not None
    assert phone.listening                                   # both streams had sent a message
    assert set(asked) == set(tool.PAGE_DATA) | {"/stream/live", "/stream/game"}
    assert all(task.done() for task in phone.tasks)


def recorded(msgs):
    recorder = tool.Recorder(None, "/stream/game")
    recorder.msgs, recorder.at_us = msgs, [m[1].get("server_time_us", 0) + 4 for m in msgs]
    return recorder


GAME = [("state", {"state": "lobby", "game_id": 7, "server_time_us": 1}),
        ("state", {"state": "running", "game_id": 7, "server_time_us": 10}),
        ("players", {"type": "players", "players": 3, "server_time_us": 12}),
        ("state", {"state": "revealed", "game_id": 7, "server_time_us": 20})]


def test_each_phone_stream_must_carry_start_and_reveal_and_no_secret():
    assert tool.stream_problem(recorded(GAME), 7) is None
    assert tool.state_delays_us(recorded(GAME), 7) == [4, 4, 4]               # the state messages only
    assert tool.stream_problem(recorded(GAME[:2]), 7) == "no Start or no Reveal"
    assert tool.stream_problem(recorded(GAME), 8) == "no Start or no Reveal"    # another game's
    leak = ("event", {"type": "event", "kind": "game", "job": "a", "server_time_us": 15})
    assert tool.stream_problem(recorded(GAME[:3] + [leak] + GAME[3:]), 7) == "between them: an event of job a"


def test_a_stream_that_opens_late_learns_the_state_from_its_snapshot():
    snapshot = ("snapshot", {"type": "snapshot", "channel": "game",
                             "state": {"state": "running", "game_id": 7}, "server_time_us": 11})
    assert tool.stream_problem(recorded([snapshot] + GAME[2:]), 7) is None
    secret = ("snapshot", {"type": "snapshot", "channel": "live", "state": {"state": "running", "game_id": 7},
                           "events": [{"type": "event", "kind": "game", "job": "b"}], "server_time_us": 11})
    assert tool.stream_problem(recorded([secret] + GAME[2:]), 7) == "between them: an event of job b"


def admin_status(alive=True, final=False, reveal=False, state="locked"):
    return {"state": state, "ingest": {"alive": alive}, "counts_final": final, "can": {"reveal": reveal},
            "start_refused": None, "warning": None if final else "counts not final: ..."}


class Admin:
    """Admin calls that answer from a list of statuses, one per call (the last repeats), and keep
    the POSTs; Reveal is refused."""

    def __init__(self, statuses):
        self.statuses, self.posted = list(statuses), []

    async def get(self, path):
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return httpx.Response(200, json=status)

    async def post(self, path):
        self.posted.append(path)
        return httpx.Response(409 if path.endswith("/reveal") else 200, json={})


def test_stop_waits_until_job_agent_is_down():
    assert asyncio.run(tool.agent_down(Admin([admin_status(), admin_status(), admin_status(alive=False)]), 5))
    assert not asyncio.run(tool.agent_down(Admin([admin_status()]), 0.6))


def test_after_the_pause_reveal_waits_for_the_counts():
    admin = Admin([admin_status(alive=False), admin_status(alive=False), admin_status(),
                   admin_status(final=True, reveal=True)])
    rep, refused = tool.Report(), []
    asyncio.run(tool.after_outage(admin, rep, refused))
    assert rep.failures == 0 and admin.posted == ["/api/admin/reveal"]
    assert refused == [("Reveal while the counts are not final", 409, 409)]


@pytest.mark.parametrize("statuses", [
    [admin_status(final=True, reveal=True)],                                   # the pause ended too early
    [admin_status(alive=False, reveal=True), admin_status(final=True, reveal=True)],   # Reveal offered early
])
def test_a_pause_that_does_not_hold_the_counts_back_fails(statuses):
    rep = tool.Report()
    asyncio.run(tool.after_outage(Admin(statuses), rep, []))
    assert rep.failures == 1


def test_the_results_list_is_best_first_by_points_then_by_time():
    def row(total, seconds):
        return {"total": total, "answered_s": seconds}
    assert tool.best_first([row(3000, 12.4), row(3000, 15.0), row(2900, 3.1), row(0, 4.0), row(0, None)])
    assert not tool.best_first([row(3000, 15.0), row(3000, 12.4)])       # with the same points, the later first
    assert not tool.best_first([row(0, None), row(0, 4.0)])              # no answer before an answer
    assert not tool.best_first([row(2900, 1.0), row(3000, 9.9)])         # fewer points first
    assert tool.best_first([])


def test_the_range_of_a_third_holds_99_percent():
    lo, hi = tool.third_range(60)
    assert (lo, hi) == (11, 30)
    p = Fraction(1, 3)
    chance = [math.comb(60, k) * p ** k * (1 - p) ** (60 - k) for k in range(61)]
    below, above = sum(chance[:lo]), sum(chance[hi + 1:])
    assert below <= Fraction(1, 200) < below + chance[lo]
    assert above <= Fraction(1, 200) < above + chance[hi]
    assert tool.third_range(0) == (0, 0)


def test_the_run_closes_with_two_checks_over_its_games(capsys):
    games = [{"game": g, "seconds": 60, "q1_model": 5, "q1_log": 5, "c_runs": 6, "c_hits": 2, "q2_expected": 2.0}
             for g in range(10)]
    rep = tool.Report()
    tool.summary(games, rep)
    assert rep.failures == 0 and "C hit 20 of its 60 runs (33%)" in capsys.readouterr().out
    games[3]["q1_log"] = 4
    for g in games[:5]:
        g["c_hits"] = 6                                                 # 40 of 60: far too many
    rep = tool.Report()
    tool.summary(games, rep)
    out = capsys.readouterr().out
    assert rep.failures == 2 and "FAIL  Q1: log == model" in out and "FAIL  C hit 40 of its 60" in out


# ---- load_page: the page's files for a class ----------------------------------------------------

def test_a_phone_loads_echarts_only_for_the_live_tab():
    files = [("/", b""), ("/static/vendor/echarts-6.1.0.min.js", b""), ("/static/fonts/caladea-OFL.txt", b""),
             ("/static/js/app.js", b"")]
    assert [p for p, _ in load_page.phone_files(files, charts=False)] == ["/", "/static/js/app.js"]
    assert [p for p, _ in load_page.phone_files(files, charts=True)] == ["/", "/static/vendor/echarts-6.1.0.min.js",
                                                                       "/static/js/app.js"]


def test_load_page_sees_every_file_byte_for_byte(capsys):
    files = [("/", b"<!doctype html>"), ("/static/js/app.js", b"x" * 1000), ("/static/fonts/f.woff2", bytes(range(256)))]
    served = dict(files)

    def answer(request):
        body = served.get(request.url.path)
        return httpx.Response(200, content=body) if body is not None else httpx.Response(404)

    def phone():
        return httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="https://rush.test")

    rep = Report()
    asyncio.run(load_page.load(5, files, phone, rep))
    assert rep.failures == 0, capsys.readouterr().out
    served["/static/js/app.js"] = b"x" * 999                            # changed on the way
    del served["/static/fonts/f.woff2"]                                 # missing
    rep = Report()
    asyncio.run(load_page.load(5, files, phone, rep))
    out = capsys.readouterr().out
    assert rep.failures == 1 and "not the committed bytes" in out and "404" in out
