"""Durable JetStream consumer on jobs.>: each start goes into SQLite once, then to the hub.

Acks come after the commit, so a crash in between only means a redelivery, which the
unique event id turns into nothing. A heartbeat's watermark counts only once the events
before it are committed. The event age (arrival minus journal stamp) is for the admin
page; counts never use it (rule 1).
"""

import asyncio
import contextlib
import json
import logging
from collections import deque
from datetime import datetime, timezone

import nats
from nats.errors import TimeoutError as NatsTimeout
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy

from .engine import US, now_us

DURABLE = "rush-app"
BATCH = 256
EARLIEST_US = 1_600_000_000 * US     # 13 Sep 2020: the floor job-agent's sane() uses
AHEAD_US = 60 * US                   # no start is stamped more than 60 s after server time
WATERMARK_AHEAD_US = 2 * US          # job-agent cannot have read the journal past now
log = logging.getLogger("rush.ingest")


def valid_start(e, now_us):
    """A start event as job-agent sends it, stamped in a believable range. Out-of-range
    numbers are refused here: one that the database cannot store would otherwise fail
    its batch on every redelivery and stop ingestion for good."""
    return (isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] != ""
            and e.get("kind") in ("game", "project") and isinstance(e.get("job"), str)
            and e["job"] != "" and type(e.get("ts_us")) is int
            and EARLIEST_US < e["ts_us"] <= now_us + AHEAD_US
            and isinstance(e.get("host"), str) and isinstance(e.get("note", ""), str))


def valid_watermark(w, now_us):
    """A watermark in the future would mark counts final before they are, and it would
    stay (the highest watermark is kept), so it is refused."""
    return type(w) is int and EARLIEST_US < w <= now_us + WATERMARK_AHEAD_US


def local_midnight_utc():
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Ingest:
    def __init__(self, settings, db, hub, game, clock=now_us):
        self.settings, self.db, self.hub, self.game, self.now_us = settings, db, hub, game, clock
        self.connected = False
        self.heartbeat = None           # the last heartbeat from job-agent
        self.heartbeat_us = None        # server time it arrived
        self.ages_us = deque(maxlen=200)
        self.stored = 0

    def handle(self, msgs):
        """Store the new starts of one batch, pass them on, then apply its heartbeats."""
        now = self.now_us()
        rows, beats = [], []
        for m in msgs:
            try:
                data = json.loads(m.data)
                if m.subject == "jobs.heartbeat":
                    if not valid_watermark(data.get("watermark_us"), now):
                        raise ValueError("heartbeat watermark missing or out of range")
                    beats.append(data)
                elif m.subject.startswith("jobs.start."):
                    if not valid_start(data, now) or m.subject != f"jobs.start.{data['kind']}.{data['job']}":
                        raise ValueError("start event is out of range or does not match its subject")
                    rows.append((data["id"], data["kind"], data["job"], data["ts_us"], data["host"],
                                 data.get("note", ""), m.metadata.sequence.stream, now))
            except (ValueError, TypeError, AttributeError) as err:
                log.warning("ignored a bad message on %s (%s)", m.subject, type(err).__name__)
        new = self.db.add_events(rows) if rows else []
        for _id, kind, job, ts, _host, note, _seq, received in new:
            self.ages_us.append(received - ts)
            message = {"type": "event", "kind": kind, "job": job, "ts_us": ts}
            if note:
                message["note"] = note
            self.hub.publish("live", message)
        self.stored += len(new)
        for beat in beats:
            self.game.set_watermark(beat["watermark_us"])
            self.heartbeat, self.heartbeat_us = beat, now
        return new

    def alive(self):
        """Connected, with a heartbeat from job-agent in the last 5 s."""
        return (self.connected and self.heartbeat_us is not None
                and self.now_us() - self.heartbeat_us < 5 * US)

    def status(self, hidden):
        """For the admin page. While A, B, C are secret (`hidden`) it leaves out everything
        that changes with each of their starts: the stored count, job-agent's published
        count and the event ages, since watching them tick would show when A, B, C start."""
        now = self.now_us()
        out = {"connected": self.connected, "alive": self.alive(),
               "heartbeat_age_s": None if self.heartbeat_us is None else (now - self.heartbeat_us) / US}
        if hidden:
            return out
        ages = sorted(self.ages_us)
        out["events_stored"] = self.stored
        out["agent"] = None if self.heartbeat is None else {
            k: self.heartbeat.get(k) for k in ("host", "published", "duplicates", "agent_start_us")}
        out["event_age_ms"] = None if not ages else {
            "median": ages[len(ages) // 2] / 1000, "p99": ages[int(0.99 * (len(ages) - 1))] / 1000,
            "max": ages[-1] / 1000, "of_last": len(ages)}
        return out

    async def _error(self, err):
        log.warning("NATS: %s", type(err).__name__)

    async def _disconnected(self):
        self.connected = False
        log.warning("NATS disconnected")

    async def _reconnected(self):
        self.connected = True
        log.info("NATS reconnected")

    async def run(self):
        """Consume JOBS until cancelled; reconnect after any failure."""
        while True:
            nc = None
            try:
                s = self.settings
                nc = await nats.connect(s.nats_url, user=s.nats_user, password=s.nats_password,
                                        name="rush-app", inbox_prefix="_INBOX_app", connect_timeout=5,
                                        max_reconnect_attempts=-1, reconnect_time_wait=2,
                                        error_cb=self._error, disconnected_cb=self._disconnected,
                                        reconnected_cb=self._reconnected)
                config = ConsumerConfig(durable_name=DURABLE, ack_policy=AckPolicy.EXPLICIT,
                                        deliver_policy=DeliverPolicy.BY_START_TIME,
                                        opt_start_time=local_midnight_utc())  # first start only
                sub = await nc.jetstream().pull_subscribe("jobs.>", durable=DURABLE, stream="JOBS",
                                                          config=config, inbox_prefix=b"_INBOX_app.")
                self.connected = True
                log.info("consuming JOBS as %s (durable %s)", s.nats_user, DURABLE)
                # Drain any backlog in big batches; once caught up, fetch one message at a
                # time: a batch fetch waits for its batch to fill, which would delay each start.
                batch = BATCH
                while True:
                    try:
                        msgs = await sub.fetch(batch, timeout=1 if batch > 1 else 5)
                    except NatsTimeout:
                        batch = 1
                        continue
                    self.handle(msgs)
                    for m in msgs:
                        await m.ack()
                    if len(msgs) < batch:
                        batch = 1
            except asyncio.CancelledError:
                raise
            except Exception as err:        # the type only: a message could hold connection details
                log.warning("ingest stopped (%s); retrying in 2 s", type(err).__name__)
            finally:
                self.connected = False
                if nc is not None:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(nc.close(), 2)
            await asyncio.sleep(2)
