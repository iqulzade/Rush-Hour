import { ApiError, LiveStream, makeApi, retryDelay } from "/static/js/net.js";
import { eq, ok } from "./assert.js";

class FakeES {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 2;
  static made = [];

  constructor(url) {
    this.url = url;
    this.readyState = FakeES.CONNECTING;
    this.listeners = {};
    this.closed = false;
    FakeES.made.push(this);
  }

  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  close() { this.closed = true; this.readyState = FakeES.CLOSED; }
  emit(type, data, id = "") { for (const fn of this.listeners[type] || []) fn({ data: JSON.stringify(data), lastEventId: id }); }
  opened() { this.readyState = FakeES.OPEN; this.onopen(); }
}

/** A stream with fake parts: the scheduled reopens are kept, not run. */
function setup() {
  FakeES.made = [];
  const log = { statuses: [], messages: [], reopens: 0, scheduled: [], cancelled: [], observed: [] };
  const stream = new LiveStream("/stream/live", {
    types: ["snapshot", "event"],
    EventSourceImpl: FakeES,
    random: () => 0.5,
    clock: { observe: (us) => log.observed.push(us) },
    onMessage: (type, data, id) => log.messages.push([type, data.job, id]),
    onStatus: (s) => log.statuses.push(s),
    onReopen: () => { log.reopens++; },
    schedule: (fn, ms) => { log.scheduled.push([fn, ms]); return log.scheduled.length; },
    cancel: (t) => log.cancelled.push(t),
  });
  return { stream, log };
}

export const tests = [
  ["waits are random between 1 s and a cap that doubles up to 30 s", () => {
    eq(retryDelay(0, () => 0), 1000, "attempt 0, lowest");
    eq(retryDelay(0, () => 1), 2000, "attempt 0, highest");
    eq(retryDelay(1, () => 1), 4000, "attempt 1, highest");
    eq(retryDelay(3, () => 1), 16000, "attempt 3, highest");
    eq(retryDelay(4, () => 1), 30000, "attempt 4, capped");
    eq(retryDelay(20, () => 1), 30000, "attempt 20, capped");
    eq(retryDelay(4, () => 0.5), 15500, "attempt 4, middle");
  }],

  ["a 502 closes the stream: it is reopened after a jittered wait, then the page reloads", () => {
    const { stream, log } = setup();
    stream.open();
    const first = FakeES.made[0];
    first.opened();
    eq(log.reopens, 0, "no reload on the first open");
    first.readyState = FakeES.CLOSED;             // what a browser does on any answer but 200
    first.onerror();
    eq(stream.status, "lost", "status");
    eq(log.scheduled.length, 1, "one reopen planned");
    eq(log.scheduled[0][1], 1500, "wait");
    log.scheduled[0][0]();                       // the wait is over
    eq(FakeES.made.length, 2, "a new connection");
    FakeES.made[1].opened();
    eq(log.reopens, 1, "the page reloads once");
    eq(log.statuses, ["connecting", "live", "lost", "connecting", "live"], "statuses");
  }],

  ["the browser's own retry after a network error is left alone", () => {
    const { stream, log } = setup();
    stream.open();
    const es = FakeES.made[0];
    es.opened();
    es.readyState = FakeES.CONNECTING;
    es.onerror();
    eq(stream.status, "reconnecting", "status");
    eq(log.scheduled.length, 0, "nothing planned");
    es.opened();                                 // back, with its last id: the gap is replayed
    eq(log.reopens, 0, "no reload");
    eq(FakeES.made.length, 1, "same connection");
  }],

  ["the waits grow while it fails and start over after a success", () => {
    const { stream, log } = setup();
    stream.open();
    const fail = () => { const es = FakeES.made.at(-1); es.readyState = FakeES.CLOSED; es.onerror(); };
    fail();
    log.scheduled.at(-1)[0]();
    fail();
    eq(log.scheduled.map(([, ms]) => ms), [1500, 2500], "waits");
    log.scheduled.at(-1)[0]();
    FakeES.made.at(-1).opened();
    fail();
    eq(log.scheduled.at(-1)[1], 1500, "after a success");
  }],

  ["messages reach the page with their id and feed the clock", () => {
    const { stream, log } = setup();
    stream.open();
    const es = FakeES.made[0];
    es.emit("event", { type: "event", job: "health-check", server_time_us: 123 }, "run-7");
    eq(log.messages, [["event", "health-check", "run-7"]], "messages");
    eq(log.observed, [123], "clock");
    es.listeners.event[0]({ data: "not json", lastEventId: "" });
    eq(log.messages.length, 1, "bad data dropped");
  }],

  ["waking up opens a fresh connection now and reloads", () => {
    const { stream, log } = setup();
    stream.open();
    FakeES.made[0].opened();
    stream.wake();
    ok(FakeES.made[0].closed, "the old one is closed");
    FakeES.made[1].opened();
    eq(log.reopens, 1, "reload");
  }],

  ["close cancels a planned reopen, and old connections stay quiet", () => {
    const { stream, log } = setup();
    stream.open();
    const es = FakeES.made[0];
    es.readyState = FakeES.CLOSED;
    es.onerror();
    stream.close();
    eq(log.cancelled, [1], "cancelled");
    eq(es.onerror, null, "no handler left on the old connection");
  }],

  ["requests feed the clock and raise the server's own message", async () => {
    const samples = [];
    const clock = { sample: (us, t0, t1) => samples.push([us, t1 - t0]) };
    let t = 0;
    const answers = [
      { ok: true, status: 200, json: async () => ({ type: "state", server_time_us: 42 }) },
      { ok: false, status: 409, json: async () => ({ error: "joining is closed", server_time_us: 43 }) },
      { ok: false, status: 502, json: async () => { throw new Error("html"); } },
    ];
    const calls = [];
    const fetchImpl = async (path, init) => { calls.push([path, init.method, init.body]); t += 30; return answers.shift(); };
    const api = makeApi(clock, fetchImpl, () => t);
    eq((await api.get("/api/state")).type, "state", "answer");
    let err = null;
    try { await api.post("/api/join", { pin: "123456" }); } catch (e) { err = e; }
    ok(err instanceof ApiError && err.status === 409 && err.message === "joining is closed", "409 with its reason");
    err = null;
    try { await api.get("/api/state"); } catch (e) { err = e; }
    ok(err instanceof ApiError && err.status === 502, "502 without JSON");
    eq(samples, [[42, 30], [43, 30]], "clock samples");
    eq(calls[1], ["/api/join", "POST", "{\"pin\":\"123456\"}"], "the request");
  }],
];
