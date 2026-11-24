"""The test and check tools: the admin token never leaves this machine, and only the game's
names are looked up at a public DNS server."""

import socket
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
