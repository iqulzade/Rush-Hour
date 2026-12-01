"""clock.py's parser of `w32tm /stripchart ... /dataonly` (the Start gate depends on it),
its SNTP query where w32tm does not exist, and config.py's errors, which name a variable but never show its value."""

import asyncio
import socket
import threading
import time

import pytest

from app import clock, config

REAL = """Tracking 10.13.2.4 [10.13.2.4:123].
Collecting 1 samples.
The current time is 11/23/2026 7:23:53 PM.
19:23:53, -00.0001742s
"""


@pytest.mark.parametrize("output, want", [
    (REAL, -0.0001742),                                         # the output seen on 23 Nov
    (REAL.replace("-00.0001742", "+00.0002113"), 0.0002113),
    (REAL + "19:23:54, +00.0000500s\n", 0.00005),              # several samples: the last one
    (REAL.replace("-00.0001742s", "error: 0x800705B4"), None),  # a failed sample
    ("The following error occurred: The RPC server is unavailable.\n", None),
    ("", None),
])
def test_parse(output, want):
    assert clock.parse(output) == (pytest.approx(want) if want is not None else None)


def test_config_errors_name_the_variable_but_not_the_value(monkeypatch):
    monkeypatch.setenv("NATS_APP_PASSWORD", "shortsecret")
    monkeypatch.setenv("RUSH_ADMIN_TOKEN", "t" * 40)
    monkeypatch.setenv("RUSH_COOKIE_KEY", "ab" * 32)
    with pytest.raises(config.ConfigError) as err:
        config.from_env()
    assert "NATS_APP_PASSWORD" in str(err.value) and "shortsecret" not in str(err.value)
    monkeypatch.setenv("NATS_APP_PASSWORD", "p" * 20)
    monkeypatch.setenv("RUSH_COOKIE_KEY", "zz" * 32)
    with pytest.raises(config.ConfigError) as err:
        config.from_env()
    assert str(err.value) == "RUSH_COOKIE_KEY must be hexadecimal"
    monkeypatch.setenv("RUSH_COOKIE_KEY", "ab" * 32)
    settings = config.from_env()
    assert "p" * 20 not in repr(settings) and "t" * 40 not in repr(settings)


# ---- SNTP, where w32tm does not exist (the Docker demo, Linux, macOS) ----------------------

def answer_once(make_reply):
    """A UDP socket on 127.0.0.1 that answers one query with make_reply(query); its port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(5)

    def run():
        with s:
            try:
                data, addr = s.recvfrom(512)
            except OSError:
                return
            reply = make_reply(data)
            if reply:
                s.sendto(reply, addr)

    threading.Thread(target=run, daemon=True).start()
    return s.getsockname()[1]


def reply(query, mode=4, stratum=2, leap=0, origin=None, ahead_s=0.0, size=48):
    """A server's answer to `query`, with one field changed at a time."""
    now = clock.ntp_bytes(time.time_ns() + int(ahead_s * 1e9))
    out = (bytes([(leap << 6) | (4 << 3) | mode, stratum, 6, 0xE9]) + bytes(8) + b"TEST" + now
           + (query[40:48] if origin is None else origin) + now + now)
    return out[:size]


@pytest.mark.parametrize("change, want", [
    ({}, 0.0),
    ({"ahead_s": 2.0}, 2.0),                 # positive: the host is ahead, as w32tm shows it
    ({"ahead_s": -1.5}, -1.5),
    ({"mode": 3}, None),                     # a client, not a server
    ({"stratum": 0}, None),                  # "kiss of death" or unset
    ({"stratum": 16}, None),                 # unsynchronized
    ({"leap": 3}, None),                     # alarm: the server's clock is not set
    ({"origin": bytes(8)}, None),            # not the answer to our query
    ({"size": 47}, None),                    # cut short
])
def test_sntp_offset(change, want):
    port = answer_once(lambda query: reply(query, **change))
    got = clock.sntp_offset("127.0.0.1", port, timeout=2)
    assert got == (pytest.approx(want, abs=0.02) if want is not None else None)


def test_sntp_without_an_answer_is_unknown():
    port = answer_once(lambda query: None)
    assert clock.sntp_offset("127.0.0.1", port, timeout=0.3) is None


def test_ntp_timestamps_round_trip():
    ns = 1_796_097_779_711_974_123
    assert abs(clock.ntp_ns(clock.ntp_bytes(ns)) - ns) <= 1      # 32-bit fraction: under 1 ns


def test_measure_asks_by_sntp_where_w32tm_does_not_exist(monkeypatch):
    monkeypatch.setattr(clock.shutil, "which", lambda name: None)
    monkeypatch.setattr(clock, "sntp_offset", lambda host: 0.000123 if host == "cron" else None)
    assert clock.measure("cron") == 0.000123


def test_the_docker_standins_clock_answers_the_app_at_about_zero():
    """The app's own check against the stand-in's SNTP answerer (docker/cron_standin.py), as in
    the Docker demo: one clock, so about 0."""
    from cron_standin import Sntp

    loop = asyncio.new_event_loop()
    ready = threading.Event()
    held = {}

    def run():
        asyncio.set_event_loop(loop)
        held["transport"], _ = loop.run_until_complete(
            loop.create_datagram_endpoint(Sntp, local_addr=("127.0.0.1", 0)))
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5)
    try:
        offset = clock.sntp_offset("127.0.0.1", held["transport"].get_extra_info("sockname")[1], timeout=2)
        assert offset is not None and abs(offset) < 0.005
    finally:
        loop.call_soon_threadsafe(held["transport"].close)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
