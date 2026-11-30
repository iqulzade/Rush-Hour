// The server's clock on the phone (rule 5: the server is the only clock).
//
// A request answered with server_time_us pins the offset to within half its round trip, so
// the sample with the shortest trip of the last few minutes is used. A stream message only
// shows that the server is at least that far ahead (the message took some time to arrive).
// Between samples the phone counts with its monotonic clock, which no change of the phone's
// own clock can move.

export const TIME_ZONE = "Asia/Baku";        // the servers' time zone, as in team5_model
const WINDOW_MS = 5 * 60 * 1000;            // samples older than this give way to newer ones

export class ServerClock {
  constructor(localNow = () => performance.timeOrigin + performance.now()) {
    this.localNow = localNow;
    this.samples = [];                       // {offset, rtt, at}
    this.floor = -Infinity;                  // the offset is at least this (stream messages)
  }

  /** A request sent at local time t0 and answered at t1; the server's time is in the answer. */
  sample(serverUs, t0, t1) {
    if (!Number.isFinite(serverUs) || !(t1 >= t0)) return;
    this.samples.push({ offset: serverUs / 1000 - (t0 + t1) / 2, rtt: t1 - t0, at: t1 });
    this.samples = this.samples.filter((s) => t1 - s.at <= WINDOW_MS).slice(-12);
  }

  /** A stream message stamped by the server at serverUs, arriving now. */
  observe(serverUs, arrivedAt = this.localNow()) {
    if (Number.isFinite(serverUs)) this.floor = Math.max(this.floor, serverUs / 1000 - arrivedAt);
  }

  /** The best estimate of server minus local time, in ms; null before any sample. */
  offset() {
    let best = null;
    for (const s of this.samples) if (best === null || s.rtt < best.rtt) best = s;
    if (best === null) return Number.isFinite(this.floor) ? this.floor : null;
    return Math.max(best.offset, this.floor);
  }

  get ready() { return this.offset() !== null; }

  /** The server's time now, in ms since 1970 (the phone's own clock until a sample came). */
  now() {
    return this.localNow() + (this.offset() ?? 0);
  }
}

const pad = (n) => String(n).padStart(2, "0");

/** A countdown to a deadline: "0:43", "1:41:43"; whole seconds rounded up, never below 0:00. */
export function formatCountdown(ms) {
  const s = Math.max(0, Math.ceil(ms / 1000));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
}

/** Time since a moment, counting up in whole seconds: "1:05". */
export function formatElapsed(ms) {
  return formatCountdown(Math.floor(Math.max(0, ms) / 1000) * 1000);
}

const clockFormat = new Intl.DateTimeFormat("en-GB", {
  timeZone: TIME_ZONE, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

/** A time of day on the servers' clock, e.g. "12:48:17". */
export function formatClock(epochMs) {
  return clockFormat.format(new Date(epochMs));
}

/** Hours and minutes on the servers' clock, e.g. "14:30". */
export function formatHM(epochMs) {
  return formatClock(epochMs).slice(0, 5);
}

/** The seconds from fromUs to us (server microseconds), cut to the millisecond: 1.234567 s is
    1.234. The server cuts the results' times the same way, so a phone's own line and the tables
    always show the same number. */
export function secondsAfter(us, fromUs) {
  return Math.floor((us - fromUs) / 1000) / 1000;
}

/** A player's time: the seconds from Stop to their answers, "12.123 s"; "–" without. */
export function answeredText(seconds) {
  return typeof seconds === "number" ? `${seconds.toFixed(3)} s` : "–";
}

/** Minute m of a day (0 to 1439) as "HH:MM". */
export function formatMinute(m) {
  return `${pad(Math.floor(m / 60) % 24)}:${pad(m % 60)}`;
}
