"""The clock offset to 10.13.2.4, measured with one NTP query every 64 s.

This NTP query is the one runtime request from 10.13.2.3 to 10.13.2.4 besides Windows
Time's own (hard rule 2, exception approved on 23 Nov 2026). Start needs a recent
offset under 1 ms. An offset that cannot be read counts as unknown, which blocks Start.

On Windows (the service) the query is `w32tm /stripchart`. Where w32tm does not exist (the
Docker demo, Linux, macOS) it is one plain SNTP query (RFC 4330) from the standard library.
"""

import asyncio
import logging
import re
import shutil
import socket
import struct
import subprocess
import time

from .engine import now_us

EVERY_S = 64
log = logging.getLogger("rush.clock")
SAMPLE = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2},\s*([+-]\d+(?:\.\d+)?)s\s*$")
NTP_EPOCH_S = 2_208_988_800              # seconds from 1900 (NTP's era) to 1970 (Unix time)


def parse(output):
    """The offset in seconds from `w32tm /stripchart ... /dataonly` output, or None.

    A sample line looks like "19:10:21, +00.0002113s"; a failed one like
    "19:10:21, error: 0x800705B4".
    """
    offset = None
    for line in output.splitlines():
        match = SAMPLE.match(line)
        if match:
            offset = float(match.group(1))
    return offset


def ntp_bytes(ns):
    """Unix time in nanoseconds as a 64-bit NTP timestamp (seconds since 1900, 32-bit fraction)."""
    secs, rest = divmod(ns, 1_000_000_000)
    return struct.pack("!II", (secs + NTP_EPOCH_S) & 0xFFFFFFFF, (rest << 32) // 1_000_000_000)


def ntp_ns(data):
    """A 64-bit NTP timestamp as Unix time in nanoseconds."""
    secs, frac = struct.unpack("!II", data)
    return (secs - NTP_EPOCH_S) * 1_000_000_000 + ((frac * 1_000_000_000) >> 32)


def sntp_offset(host, port=123, timeout=5.0):
    """One SNTP query: the offset in seconds, positive when `host` is ahead of this clock (as
    w32tm shows it), or None for no answer or one that is not a proper server reply."""
    head = bytes([(4 << 3) | 3]) + bytes(39)                 # version 4, mode 3 (client); the rest zero
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            t1 = time.time_ns()
            stamp = ntp_bytes(t1)                            # our transmit time: the server returns it
            s.sendto(head + stamp, (host, port))
            data, _ = s.recvfrom(512)
            t4 = time.time_ns()
    except OSError:                                          # timeouts, unknown names, refusals
        return None
    if len(data) < 48:
        return None
    leap, mode, stratum = data[0] >> 6, data[0] & 7, data[1]
    if mode != 4 or leap == 3 or not 1 <= stratum <= 15 or data[24:32] != stamp:
        return None                                          # not a server, unsynchronized, or not our query
    t2, t3 = ntp_ns(data[32:40]), ntp_ns(data[40:48])
    return ((t2 - t1) + (t3 - t4)) / 2 / 1e9


def measure(host):
    if shutil.which("w32tm") is None:                        # not Windows: ask the host directly
        return sntp_offset(host)
    try:
        done = subprocess.run(["w32tm", "/stripchart", f"/computer:{host}", "/samples:1", "/dataonly"],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as err:
        log.warning("w32tm failed (%s)", type(err).__name__)
        return None
    return parse(done.stdout)


async def watch(game, host, every=EVERY_S):
    """Measure now and then every `every` seconds; a thread keeps the event loop free."""
    while True:
        offset = await asyncio.to_thread(measure, host)
        game.set_offset(offset, now_us())
        if offset is None:
            log.warning("clock offset to %s unknown: Start is blocked", host)
        await asyncio.sleep(every)
