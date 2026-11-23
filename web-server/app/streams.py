"""The hub (message ids and a replay buffer) and the SSE streams /stream/live and /stream/game.

Every message carries `server_time_us`, so phones can show an accurate countdown, and an
id "<run>-<n>". A browser that reconnects sends the id back as Last-Event-ID and gets the
messages it missed from the buffer, or a fresh snapshot when the id is from an earlier
run of the app or too old. Each message passes the secrecy filter when the stream hands
it on, with the state at that moment, so an A, B or C event queued before Start is
dropped if it is handed on after Start. FastAPI pings an idle stream every 15 s (Cloudflare
cuts a response that is silent for 125 s).
"""

import asyncio
from collections import deque

from fastapi.sse import ServerSentEvent

from .engine import now_us
from .security import public

CHANNELS = ("live", "game")
QUEUE_LIMIT = 500        # messages waiting for one client before its stream is closed


class Hub:
    def __init__(self, size=1000):
        self.run = format(now_us(), "x")     # a new prefix for every run of the app
        self.n = 0
        self.buffer = deque(maxlen=size)     # (n, channels, message)
        self.queues = {}                     # asyncio.Queue -> channel

    def event_id(self, n):
        return f"{self.run}-{n}"

    def publish(self, channels, message):
        if isinstance(channels, str):
            channels = (channels,)
        self.n += 1
        item = (self.n, frozenset(channels), {**message, "server_time_us": now_us()})
        self.buffer.append(item)
        for queue, channel in list(self.queues.items()):
            if channel in item[1]:
                if queue.qsize() >= QUEUE_LIMIT:
                    self._close(queue)
                else:
                    queue.put_nowait(item)
        return item

    def _close(self, queue):
        """A client too slow to keep up: drop what waits for it and end its stream (None).
        The browser reconnects with its last id and gets the rest or a snapshot."""
        self.queues.pop(queue, None)
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(None)

    def subscribe(self, channel, last_event_id=None):
        """(queue, missed, n): a queue for new messages, the buffered messages after
        last_event_id (None: send a snapshot instead), and the id the snapshot gets."""
        queue = asyncio.Queue()
        self.queues[queue] = channel
        return queue, self._missed(channel, last_event_id), self.n

    def _missed(self, channel, last_event_id):
        run, _, n = (last_event_id or "").partition("-")
        if run != self.run or not n.isdigit() or int(n) > self.n:
            return None
        n = int(n)
        if n < self.n and (not self.buffer or self.buffer[0][0] > n + 1):
            return None                      # some of the missed messages left the buffer
        return [item for item in self.buffer if item[0] > n and channel in item[1]]

    def unsubscribe(self, queue):
        self.queues.pop(queue, None)


def _sse(hub, game, item):
    n, _, message = item
    out = public(message, game.state)
    if out is None:
        return None
    return ServerSentEvent(data=out, id=hub.event_id(n), event=out["type"])


async def messages(hub, game, channel, last_event_id=None):
    """The events of one SSE connection: a snapshot or the missed messages, then new ones."""
    queue, missed, n = hub.subscribe(channel, last_event_id)
    try:
        if missed is None:
            snapshot = {"type": "snapshot", "channel": channel, "state": game.public_state(),
                        "server_time_us": now_us()}
            yield ServerSentEvent(data=snapshot, id=hub.event_id(n), event="snapshot")
        else:
            for item in missed:
                event = _sse(hub, game, item)
                if event is not None:
                    yield event
        while True:
            item = await queue.get()
            if item is None:
                return                       # closed by the hub: the client fell behind
            event = _sse(hub, game, item)
            if event is not None:
                yield event
    finally:
        hub.unsubscribe(queue)
