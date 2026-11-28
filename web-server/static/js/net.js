// Requests to the app and its live streams.
//
// Every JSON answer carries server_time_us, which feeds the server clock. A stream that the
// browser closes for good (any answer but 200, e.g. Cloudflare's 502 while the app restarts)
// is reopened after a random wait that grows from 1-2 s to 1-30 s ("full jitter"), so a class
// does not come back in one burst; after such a reopen the page reloads what it shows. A
// stream the browser is retrying by itself (a network error) is left alone: it comes back
// with its last id and gets the missed messages.

export class ApiError extends Error {
  constructor(status, message, body) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

/** get(path) and post(path, body) for the app's JSON routes. */
export function makeApi(clock, fetchImpl = (...args) => fetch(...args),
                        now = () => performance.timeOrigin + performance.now()) {
  async function request(method, path, body) {
    const init = { method, headers: { Accept: "application/json" }, cache: "no-store", credentials: "same-origin" };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const t0 = now();
    const response = await fetchImpl(path, init);
    const t1 = now();
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    if (data && typeof data.server_time_us === "number") clock.sample(data.server_time_us, t0, t1);
    if (!response.ok) throw new ApiError(response.status, (data && data.error) || `the server answered ${response.status}`, data);
    return data;
  }
  return { get: (path) => request("GET", path), post: (path, body) => request("POST", path, body) };
}

export const RETRY_MIN_MS = 1000;
export const RETRY_CAP_MS = 30000;

/** The wait before reopen number `attempt` (0, 1, ...): random between 1 s and min(30 s, 2 s * 2^attempt). */
export function retryDelay(attempt, random = Math.random) {
  const cap = Math.min(RETRY_CAP_MS, 2 * RETRY_MIN_MS * 2 ** attempt);
  return RETRY_MIN_MS + random() * (cap - RETRY_MIN_MS);
}

/** One SSE stream with its status: "connecting", "live", "reconnecting" or "lost". */
export class LiveStream {
  constructor(path, { types, onMessage, onStatus = () => {}, onReopen = () => {}, clock = null,
                      EventSourceImpl = globalThis.EventSource, schedule = (f, ms) => setTimeout(f, ms),
                      cancel = (t) => clearTimeout(t), random = Math.random }) {
    Object.assign(this, { path, types, onMessage, onStatus, onReopen, clock, schedule, cancel, random });
    this.ES = EventSourceImpl;
    this.es = null;
    this.timer = null;
    this.attempt = 0;
    this.reopened = false;
    this.status = null;                      // none yet: the first change is reported too
  }

  open() {
    this.close();
    const es = new this.ES(this.path);
    this.es = es;
    this.setStatus("connecting");
    es.onopen = () => {
      if (this.es !== es) return;
      this.attempt = 0;
      this.setStatus("live");
      if (this.reopened) {                   // a new connection got a snapshot, not the gap
        this.reopened = false;
        this.onReopen();
      }
    };
    es.onerror = () => {
      if (this.es !== es) return;
      if (es.readyState === this.ES.CLOSED) this.retry();
      else this.setStatus("reconnecting");     // the browser retries by itself
    };
    for (const type of this.types) es.addEventListener(type, (event) => this.handle(type, event));
  }

  handle(type, event) {
    let data;
    try {
      data = JSON.parse(event.data);
    } catch {
      return;
    }
    if (this.clock && typeof data.server_time_us === "number") this.clock.observe(data.server_time_us);
    this.onMessage(type, data, event.lastEventId);
  }

  retry() {
    this.close();
    this.setStatus("lost");
    const delay = retryDelay(this.attempt++, this.random);
    this.timer = this.schedule(() => {
      this.timer = null;
      this.reopened = true;
      this.open();
    }, delay);
  }

  /** The phone woke up or came back online: start a fresh connection now. */
  wake() {
    this.attempt = 0;
    this.reopened = true;
    this.open();
  }

  close() {
    if (this.timer !== null) {
      this.cancel(this.timer);
      this.timer = null;
    }
    if (this.es) {
      this.es.onopen = this.es.onerror = null;
      this.es.close();
      this.es = null;
    }
  }

  setStatus(status) {
    if (status !== this.status) {
      this.status = status;
      this.onStatus(status);
    }
  }
}
