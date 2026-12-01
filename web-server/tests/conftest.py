"""Make shared/ (the models), cron-server/ (job_agent.py), docker/ (the cron server's
stand-in), web-server/nats/ (check_starts.py), web-server/tools/ (check_stream.py) and web-server/ (the app)
importable in tests, plus shared fixtures."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for folder in ("shared", "cron-server", "docker", "web-server/nats", "web-server/tools", "web-server"):
    path = str(ROOT / folder)
    if path not in sys.path:
        sys.path.insert(0, path)

US = 1_000_000
NOW = 1_795_440_000 * US                 # Mon 23 Nov 2026 17:20:00 Baku, on a whole second
TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeClock:
    """Server time in microseconds that only moves when a test moves it."""

    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += round(seconds * US)


class Msg:
    """A JetStream message as ingest sees it."""

    class _Seq:
        def __init__(self, n):
            self.stream = n

    class _Meta:
        def __init__(self, n):
            self.sequence = Msg._Seq(n)

    def __init__(self, subject, payload, seq=1):
        self.subject = subject
        self.data = payload if isinstance(payload, bytes) else __import__("json").dumps(payload).encode()
        self.metadata = Msg._Meta(seq)


def start_msg(job, ts_us, kind="game", seq=1, event_id=None, note=None):
    payload = {"id": event_id or f"cursor-{job}-{ts_us}", "job": job, "kind": kind,
               "ts_us": ts_us, "host": "ubuntu-server"}
    if note:
        payload["note"] = note
    return Msg(f"jobs.start.{kind}.{job}", payload, seq)


def heartbeat_msg(watermark_us, seq=1):
    return Msg("jobs.heartbeat", {"watermark_us": watermark_us, "host": "ubuntu-server",
                                  "published": 0, "duplicates": 0, "agent_start_us": NOW}, seq)


def ready(game):
    """What Start needs: a good NTP measurement and a fresh watermark."""
    game.set_offset(0.0002, game.now_us())
    game.set_watermark(game.now_us())


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def settings(tmp_path):
    from app.config import Settings
    return Settings(nats_password="p" * 20, admin_token=TOKEN, cookie_key=bytes(range(32)),
                    db_path=tmp_path / "rush.db")


@pytest.fixture
def make_app(settings, clock):
    """create_app() with the test settings and clock and no background tasks."""
    from app.main import create_app

    def make(**kwargs):
        return create_app(settings, clock_us=clock, background=False, **kwargs)
    return make
