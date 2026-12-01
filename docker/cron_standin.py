"""A stand-in for the cron server (10.13.2.4) in the Docker demo.

The real cron server runs the timers A, B, C and the 17 project jobs under systemd, and
job-agent (cron-server/job_agent.py) sends every start from the journal to NATS. Here
nothing runs and there is no journal: this script sends the same messages, on the same
subjects, as the user `agent`, at the moments the timers would start:

  jobs.start.game.a|b|c     A at seconds = 2 (mod 4), B at seconds = 0 (mod 6), C once in
                            every 10 s at a random moment (RandomizedDelaySec=10s). Each is
                            stamped when it is sent, 6 to 11 ms after its moment, as systemd
                            stamps a real start.
  jobs.start.project.<job>  the 17 project jobs, at the minutes app/schedule.py gives for
                            today (V_NEW of shared/team5_model.py). On start it also sends
                            today's earlier ones, as job-agent does from midnight.
  jobs.heartbeat            every second: the watermark, the stamp of the newest A, B or C.

Each start's id is also its Nats-Msg-Id, so the stream stores it once. Like chrony on the
real cron server it answers the clock check (SNTP, UDP port 123); every container shares
the host's clock, so the app measures an offset of about 0 and may start a game.

    python docker/cron_standin.py      NATS_URL, NATS_AGENT_PASSWORD; NTP_PORT (default 123)
"""

import asyncio
import json
import logging
import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "web-server"), str(ROOT / "shared")]

from app import schedule                       # noqa: E402  (the 17 jobs' minutes today)
from app.clock import ntp_bytes                # noqa: E402

HOST = "cron-standin"
US = 1_000_000
STAMP_DELAY_S = (0.006, 0.011)        # systemd stamps a start 6 to 11 ms after its timer fires
PROJECT_DELAY_US = 500_000            # project starts: half a second into their minute
log = logging.getLogger("cron-standin")


def now_us():
    return time.time_ns() // 1000


def game_jobs(second):
    """The A and B starts due in the whole second `second` (Unix seconds: 60 is a multiple of
    4 and 6, so this holds on Baku's clock too)."""
    return [job for job, due in (("a", second % 4 == 2), ("b", second % 6 == 0)) if due]


def c_moment_us(slot_start_s, rng=random):
    """C's moment in the 10-second slot that starts at `slot_start_s`: uniform over the slot."""
    return slot_start_s * US + rng.randrange(10 * US)


def start(kind, job, ts_us, event_id=None):
    """A start as job-agent sends it: (subject, payload, Nats-Msg-Id)."""
    event_id = event_id or f"{HOST}:{kind}:{job}:{ts_us}"
    return (f"jobs.start.{kind}.{job}",
            {"id": event_id, "job": job, "kind": kind, "ts_us": ts_us, "host": HOST}, event_id)


def project_starts(now, until_us=None):
    """Today's project starts up to `until_us` (default: now), oldest first. Their stamps and
    ids are fixed, so sending them again after a restart stores nothing twice."""
    day = schedule.today(now)
    until_us = now if until_us is None else until_us
    out = []
    for job in day["jobs"]:
        for minute in job["today"]:
            ts = day["day_start_us"] + minute * 60 * US + PROJECT_DELAY_US
            if ts <= until_us:
                out.append(start("project", job["job"], ts, f"{HOST}:project:{job['job']}:{ts}"))
    return sorted(out, key=lambda s: s[1]["ts_us"])


def heartbeat(watermark_us, published, duplicates, started_us):
    return {"watermark_us": watermark_us, "host": HOST, "published": published,
            "duplicates": duplicates, "agent_start_us": started_us}


class Sntp(asyncio.DatagramProtocol):
    """Answers SNTP queries (RFC 4330) like chrony: stratum 2, synchronized, this clock."""

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        received = time.time_ns()
        if len(data) < 48 or data[0] & 7 != 3:          # only a client's query
            return
        reply = (bytes([(4 << 3) | 4, 2, data[2], 0xE9])  # no leap warning, version 4, server;
                 + bytes(8) + b"DEMO"                     # stratum 2; precision 2^-23; root delay
                 + ntp_bytes(received)                    # and dispersion 0; reference id; set now
                 + data[40:48]                            # origin: the query's transmit time
                 + ntp_bytes(received) + ntp_bytes(time.time_ns()))
        self.transport.sendto(reply, addr)


class Standin:
    def __init__(self, js, rng=random):
        self.js, self.rng = js, rng
        self.watermark_us = None
        self.published = self.duplicates = 0
        self.started_us = now_us()
        self.pending = set()

    async def send(self, subject, payload, msg_id):
        wait = 1
        while True:
            try:
                ack = await self.js.publish(subject, json.dumps(payload, separators=(",", ":")).encode(),
                                            timeout=5, stream="JOBS", headers={"Nats-Msg-Id": msg_id})
                break
            except Exception as e:          # NATS not there yet, or slow: try the same start again
                log.warning("publish failed (%s), retrying in %d s", type(e).__name__, wait)
                await asyncio.sleep(wait)
                wait = min(wait * 2, 30)
        self.published += 1
        self.duplicates += bool(ack.duplicate)
        if payload["kind"] == "game":
            self.watermark_us = max(self.watermark_us or 0, payload["ts_us"])

    async def stamp_and_send(self, kind, job):
        """Like a timer start: a few ms after its moment, stamped when it is sent."""
        await asyncio.sleep(self.rng.uniform(*STAMP_DELAY_S))
        await self.send(*start(kind, job, now_us()))

    async def c_run(self, slot_start_s):
        await asyncio.sleep(max(0.0, (c_moment_us(slot_start_s, self.rng) - now_us()) / US))
        await self.stamp_and_send("game", "c")

    async def at_stamp(self, subject, payload, msg_id):
        """A project start, sent at its own (fixed) stamp."""
        await asyncio.sleep(max(0.0, (payload["ts_us"] - now_us()) / US))
        await self.send(subject, payload, msg_id)

    async def beat(self):
        if not self.watermark_us:
            return                          # no A, B or C sent yet
        try:
            await self.js.publish("jobs.heartbeat", json.dumps(heartbeat(
                self.watermark_us, self.published, self.duplicates, self.started_us)).encode(),
                timeout=5, stream="JOBS")
        except Exception as e:              # the next second sends another
            log.warning("heartbeat not sent (%s)", type(e).__name__)

    async def run(self):
        backlog = project_starts(now_us())
        for subject, payload, msg_id in backlog:
            await self.send(subject, payload, msg_id)
        log.info("sent today's %d project starts so far; now A, B, C and the rest live", len(backlog))
        second = time.time_ns() // 1_000_000_000 + 1
        while True:
            await asyncio.sleep(max(0.0, (second * US - now_us()) / US))
            if second % 10 == 0:
                self.later(self.c_run(second))
            if second % 60 == 0:                # this minute's project starts, each at its stamp
                for s in project_starts(second * US, (second + 60) * US - 1):
                    if s[1]["ts_us"] >= second * US:
                        self.later(self.at_stamp(*s))
            await asyncio.gather(*(self.stamp_and_send("game", job) for job in game_jobs(second)))
            await self.beat()
            second += 1

    def later(self, coro):
        """Run a start in the background, keeping a reference so it is not collected."""
        task = asyncio.create_task(coro)
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)


async def main():
    import nats

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    loop = asyncio.get_running_loop()
    await loop.create_datagram_endpoint(Sntp, local_addr=("0.0.0.0", int(os.environ.get("NTP_PORT", "123"))))
    nc = await nats.connect(os.environ.get("NATS_URL", "nats://nats:4222"), user="agent",
                            password=os.environ["NATS_AGENT_PASSWORD"], name="cron-standin",
                            inbox_prefix="_INBOX_agent", max_reconnect_attempts=-1)
    log.info("connected to NATS; answering the clock check on UDP %s", os.environ.get("NTP_PORT", "123"))
    await Standin(nc.jetstream()).run()


if __name__ == "__main__":
    asyncio.run(main())
