"""The test and check tools: the admin token never leaves this machine, and only the game's
names are looked up at a public DNS server."""

import asyncio
import itertools
import socket
import struct
import sys

import httpx
import pytest

import public_dns
import test_game as tool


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
