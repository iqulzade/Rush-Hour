"""The clock offset to 10.13.2.4, measured with one NTP query every 64 s.

This NTP query is the one runtime request from 10.13.2.3 to 10.13.2.4 besides Windows
Time's own (hard rule 2, exception approved on 23 Nov 2026). Start needs a recent
offset under 1 ms. An offset that cannot be read counts as unknown, which blocks Start.
"""

import asyncio
import logging
import re
import subprocess

from .engine import now_us

EVERY_S = 64
log = logging.getLogger("rush.clock")
SAMPLE = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2},\s*([+-]\d+(?:\.\d+)?)s\s*$")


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


def measure(host):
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
