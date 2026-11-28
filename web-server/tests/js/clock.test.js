import { ServerClock, formatClock, formatCountdown } from "/static/js/clock.js";
import { eq, ok } from "./assert.js";

const clockAt = (ref) => new ServerClock(() => ref.t);

export const tests = [
  ["before any sample: the phone's time, and not ready", () => {
    const ref = { t: 1000 };
    const c = clockAt(ref);
    eq(c.ready, false, "ready");
    eq(c.offset(), null, "offset");
    eq(c.now(), 1000, "now");
  }],

  ["a request pins the server's time at the middle of its round trip", () => {
    const ref = { t: 0 };
    const c = clockAt(ref);
    c.sample(5_000_000_000, 1000, 1100);          // server 5,000,000 ms, stamped around local 1050
    eq(c.offset(), 5_000_000 - 1050, "offset");
    ref.t = 2050;
    eq(c.now(), 5_001_000, "now, 1 s later");
    ok(c.ready, "ready");
  }],

  ["the shortest round trip wins", () => {
    const c = clockAt({ t: 0 });
    c.sample(10_000_000, 0, 400);                 // offset 9800, trip 400 ms
    c.sample(10_500_000, 1000, 1020);             // offset 9490, trip 20 ms
    c.sample(11_000_000, 2000, 2300);             // offset 8850, trip 300 ms
    eq(c.offset(), 9490, "offset");
  }],

  ["samples older than five minutes give way", () => {
    const c = clockAt({ t: 0 });
    c.sample(10_000_000, 0, 10);                  // a short trip, but early
    c.sample(400_000_000, 300_000, 300_300);      // 5 min 0.3 s later, a longer trip
    eq(c.offset(), 400_000 - 300_150, "offset");
  }],

  ["a stream message raises the estimate when it proves the server is further ahead", () => {
    const c = clockAt({ t: 0 });
    c.sample(10_000_000, 0, 100);                 // estimate 9950
    c.observe(10_000_000, 0);                     // stamped at 10000 and already here at local 0
    eq(c.offset(), 10_000, "offset");
    c.observe(9_000_000, 0);                      // an older message proves less: no change
    eq(c.offset(), 10_000, "offset");
  }],

  ["a stream message alone gives a first estimate", () => {
    const c = clockAt({ t: 0 });
    c.observe(7_000_000, 500);
    eq(c.offset(), 7000 - 500, "offset");
  }],

  ["bad samples are ignored", () => {
    const c = clockAt({ t: 0 });
    c.sample(Number.NaN, 0, 10);
    c.sample(1_000_000, 10, 5);                   // answered before it was sent
    eq(c.offset(), null, "offset");
  }],

  ["countdowns round whole seconds up and never go below 0:00", () => {
    eq(formatCountdown(43_000), "0:43");
    eq(formatCountdown(42_001), "0:43");
    eq(formatCountdown(1), "0:01");
    eq(formatCountdown(0), "0:00");
    eq(formatCountdown(-5000), "0:00");
    eq(formatCountdown(60_000), "1:00");
    eq(formatCountdown(6_103_000), "1:41:43");
  }],

  ["the clock shows the servers' time zone, Baku", () => {
    eq(formatClock(Date.UTC(2026, 10, 28, 8, 48, 17)), "12:48:17");
    eq(formatClock(Date.UTC(2026, 10, 28, 20, 0, 0)), "00:00:00");
  }],
];
