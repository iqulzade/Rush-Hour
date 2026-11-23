"""Create the JOBS stream on the NATS server at 10.13.2.3 and check the user rights.

Run by a human after install-nats.ps1, from the repo root:
    web-server\\.venv\\Scripts\\python web-server\\nats\\setup_stream.py

It asks for the admin, agent and app passwords (typed, never shown or printed), then:
  1. creates or updates the JOBS stream (as admin),
  2. checks that agent and app can do what they need and nothing more,
  3. removes its own check message from the stream.
Exit code 0 means every check passed. Safe to re-run.
"""

import asyncio
import getpass
import os
import sys
import uuid

import nats
from nats.js.api import DiscardPolicy, RetentionPolicy, StorageType, StreamConfig
from nats.js.errors import NotFoundError

URL = os.environ.get("NATS_URL", "nats://10.13.2.3:4222")
CHECK_SUBJECT = "jobs.check"

JOBS = StreamConfig(
    name="JOBS",
    subjects=["jobs.>"],          # job starts and heartbeats, in one ordered stream
    retention=RetentionPolicy.LIMITS,
    storage=StorageType.FILE,
    discard=DiscardPolicy.OLD,
    max_age=7 * 24 * 3600,        # seconds: keep 7 days
    max_bytes=1024**3,            # at most 1 GiB
    duplicate_window=24 * 3600,   # seconds: one Nats-Msg-Id is stored once within 24 h
    num_replicas=1,
)

failures = 0


def report(ok, text):
    global failures
    print(("PASS  " if ok else "FAIL  ") + text)
    if not ok:
        failures += 1


def password(user):
    # NATS_<USER>_PASSWORD lets a throwaway local test run unattended. Normally it asks.
    return os.environ.get(f"NATS_{user.upper()}_PASSWORD") or getpass.getpass(
        f"NATS password for '{user}': "
    )


class ErrorLog:
    """Collects the asynchronous errors the server sends, such as permission refusals."""

    def __init__(self):
        self.messages = []

    async def record(self, err):
        self.messages.append(str(err).lower())

    def refused(self):
        found = any("permissions violation" in m for m in self.messages)
        self.messages.clear()
        return found


async def connect(user, pw, errors):
    try:
        return await nats.connect(
            URL,
            user=user,
            password=pw,
            inbox_prefix=f"_INBOX_{user}",
            error_cb=errors.record,
            allow_reconnect=False,
            connect_timeout=5,
        )
    except Exception as e:
        sys.exit(f"Could not log in to {URL} as '{user}' (wrong password?): {e}")


async def settle(nc):
    await nc.flush()
    await asyncio.sleep(0.5)  # permission refusals arrive asynchronously


async def main():
    pw = {user: password(user) for user in ("admin", "agent", "app")}

    # 1. The stream, as admin.
    admin = await connect("admin", pw["admin"], ErrorLog())
    ajs = admin.jetstream()
    try:
        await ajs.stream_info("JOBS")
        await ajs.update_stream(JOBS)
        print("JOBS stream updated")
    except NotFoundError:
        await ajs.add_stream(JOBS)
        print("JOBS stream created")
    cfg = (await ajs.stream_info("JOBS")).config
    report(
        cfg.subjects == ["jobs.>"]
        and cfg.storage == StorageType.FILE
        and cfg.max_age == JOBS.max_age
        and cfg.duplicate_window == JOBS.duplicate_window,
        "JOBS stream: subjects jobs.>, on disk, kept 7 days, duplicates dropped for 24 h",
    )

    # 2. agent: may only publish job events.
    errors = ErrorLog()
    agent = await connect("agent", pw["agent"], errors)
    js = agent.jetstream()
    msg_id = f"check-{uuid.uuid4()}"
    ack = await js.publish(CHECK_SUBJECT, b"permission check", headers={"Nats-Msg-Id": msg_id})
    report(ack.stream == "JOBS" and not ack.duplicate, "agent can publish a job event (stored in JOBS)")
    ack = await js.publish(CHECK_SUBJECT, b"permission check", headers={"Nats-Msg-Id": msg_id})
    report(bool(ack.duplicate), "the same event sent twice is stored once")
    await agent.publish("check.outside", b"x")
    await settle(agent)
    report(errors.refused(), "agent cannot publish outside jobs.>")
    await agent.subscribe("jobs.>")
    await settle(agent)
    report(errors.refused(), "agent cannot read job events")
    await agent.close()

    # 3. app: may only read the stream.
    errors = ErrorLog()
    app = await connect("app", pw["app"], errors)
    js = app.jetstream()
    info = await js.stream_info("JOBS")
    report(info.config.name == "JOBS", "app can see the JOBS stream")
    sub = await js.pull_subscribe(
        CHECK_SUBJECT, durable="permcheck", stream="JOBS", inbox_prefix=b"_INBOX_app."
    )
    msgs = await sub.fetch(1, timeout=5)
    report(len(msgs) == 1 and msgs[0].data == b"permission check", "app can read job events")
    for m in msgs:
        await m.ack()
    await sub.unsubscribe()
    await js.delete_consumer("JOBS", "permcheck")
    await app.publish("jobs.start.game.check", b"fake")
    await settle(app)
    report(errors.refused(), "app cannot publish job events")
    try:
        await js.add_stream(StreamConfig(name="CHECK", subjects=["check.>"]))
        created = True
    except Exception:
        created = False
    await settle(app)
    report(not created and errors.refused(), "app cannot create streams")
    await app.close()

    # 4. Clean up, as admin.
    await ajs.purge_stream("JOBS", subject=CHECK_SUBJECT)
    try:
        await ajs.delete_stream("CHECK")  # exists only if the app could create it
    except NotFoundError:
        pass
    await admin.close()

    print()
    print("All checks passed." if failures == 0 else f"{failures} check(s) FAILED.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
