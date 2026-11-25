"""The test and check tools: the admin token never leaves this machine, and only the game's
names are looked up at a public DNS server."""

import socket
import struct
import sys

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
