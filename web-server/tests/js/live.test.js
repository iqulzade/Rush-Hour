import { Board } from "/static/js/board.js";
import { className, describeEvery, explain } from "/static/js/explain.js";
import { lanesData, windowOf } from "/static/js/lanes.js";
import { meetingSeconds, wheelOpen } from "/static/js/live.js";
import { RINGS, Wheel, at, fade, secondOf } from "/static/js/wheel.js";
import { eq, near, ok } from "./assert.js";

const DAY0 = 1_795_809_600_000_000;              // Sat 28 Nov 2026 00:00 Baku, in microseconds
const MIN = 60_000_000;

/** A small /api/schedule: two jobs, one with two daily classes. */
const SCHEDULE = {
  day_start_us: DAY0,
  jobs: [
    { job: "health-check", cron: "*/5 * * * *", heavy: false,
      classes: [{ name: "health-check", p: 5, a: 0, every: "every 5 min", at: "00:00" }], today: [0, 5, 10] },
    { job: "five-hour-test", cron: "0 */5 * * *", heavy: true,
      classes: [{ name: "five-hour-test@00", p: 1440, a: 0, every: "daily", at: "00:00" },
                { name: "five-hour-test@05", p: 1440, a: 300, every: "daily", at: "05:00" }], today: [0, 300] },
  ],
  shared: [{ minute: 0, at_us: DAY0, jobs: ["five-hour-test", "health-check"], heavy: true }],
  pairs: [
    { u: "health-check", v: "five-hour-test@00", gcd: 5, diff: 0, meets: true, every: 1440, next_us: DAY0 + 1440 * MIN },
    { u: "health-check", v: "five-hour-test@05", gcd: 5, diff: -300, meets: true, every: 1440, next_us: DAY0 + 300 * MIN },
    { u: "five-hour-test@00", v: "five-hour-test@05", gcd: 1440, diff: -300, meets: false },
  ],
  next: [], next_heavy: null,
};

function svg() {
  const node = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  document.body.append(node);
  return node;
}

export const tests = [
  ["the wheel's seconds go clockwise from the top", () => {
    eq(at(0, 50).map(Math.round), [100, 50]);
    eq(at(15, 50).map(Math.round), [150, 100]);
    eq(at(30, 50).map(Math.round), [100, 150]);
    eq(at(45, 50).map(Math.round), [50, 100]);
  }],

  ["a start falls in the second of its stamp", () => {
    eq(secondOf(DAY0 + 17_400_000), 17);
    eq(secondOf(DAY0 + 59_999_999), 59);
    eq(secondOf(DAY0 + 60_000_000), 0);
  }],

  ["stamps fade over one turn", () => {
    eq(fade(0), 1);
    near(fade(30_000), 0.575, 1e-9);
    near(fade(60_000), 0.15, 1e-9);
    near(fade(90_000), 0.15, 1e-9, "never fainter");
    eq(fade(-5), 1);
  }],

  ["the wheel stamps, fades and drops a start after one turn", () => {
    const w = new Wheel(svg(), { reducedMotion: true });
    const t = DAY0 / 1000;                       // ms
    w.stamp("a", DAY0 + 2_000_000, t + 2000);
    w.stamp("b", DAY0 + 6_000_000, t + 6000);
    w.stamp("x", DAY0 + 6_000_000, t + 6000);    // not a game job: ignored
    eq(w.counts(), { a: 1, b: 1, c: 0 });
    const dot = w.stamps[0].node;
    const [x, y] = at(2, RINGS.a);
    near(Number(dot.getAttribute("cx")), x, 1e-6, "cx");
    near(Number(dot.getAttribute("cy")), y, 1e-6, "cy");
    w.tick(t + 32_000);
    eq(dot.getAttribute("opacity"), fade(30_000).toFixed(2), "opacity");
    w.tick(t + 62_500);
    eq(w.counts(), { a: 0, b: 1, c: 0 }, "A dropped after a turn");
    ok(!dot.isConnected, "removed from the page");
  }],

  ["while hidden the wheel is shuttered and empty, and stamps are refused", () => {
    const w = new Wheel(svg());
    w.stamp("c", DAY0, null);
    w.setBridges([6, 18]);
    w.setHidden(true);
    eq(w.counts(), { a: 0, b: 0, c: 0 });
    w.stamp("a", DAY0, null);
    eq(w.counts().a, 0, "refused while hidden");
    eq(w.bridges.childElementCount, 0, "no bridges");
    eq(w.shutter.getAttribute("display"), "inline");
    w.setBridges([6]);
    eq(w.bridges.childElementCount, 0, "bridges refused while hidden");
    w.setHidden(false);
    eq(w.shutter.getAttribute("display"), "none");
  }],

  ["the hand follows the server clock, in whole seconds with reduced motion", () => {
    const smooth = new Wheel(svg());
    smooth.tick(DAY0 / 1000 + 15_500);
    ok(smooth.hand.getAttribute("transform").startsWith("rotate(93.00"), smooth.hand.getAttribute("transform"));
    const steps = new Wheel(svg(), { reducedMotion: true });
    steps.tick(DAY0 / 1000 + 15_500);
    ok(steps.hand.getAttribute("transform").startsWith("rotate(90.00"), steps.hand.getAttribute("transform"));
  }],

  ["the board counts down and says when to reload", () => {
    const list = document.createElement("ol");
    const line = document.createElement("p");
    const board = new Board(list, line);
    const at1 = DAY0 + 10 * MIN;
    board.render([{ at_us: at1, jobs: ["health-check", "sysstat-collect"], heavy: false }],
                 { at_us: DAY0 + 150 * MIN, jobs: ["offsite-sync"], heavy: true });
    eq(list.children.length, 1);
    eq(list.querySelector(".jobs").textContent, "health-check · sysstat-collect");
    eq(board.update(at1 / 1000 - 61_000), false);
    eq(list.querySelector(".count").textContent, "1:01");
    ok(line.textContent.includes("Next with a heavy job") && line.textContent.includes("offsite-sync"), line.textContent);
    eq(board.update(at1 / 1000), true, "begun");
    eq(list.querySelector(".count").textContent, "0:00");
  }],

  ["the heavy line only when that rush hour is not already listed, and names never break", () => {
    const list = document.createElement("ol");
    const line = document.createElement("p");
    const heavy = { at_us: DAY0 + 150 * MIN, jobs: ["health-check", "offsite-sync"], heavy: true };
    new Board(list, line).render([heavy], heavy, DAY0 / 1000);
    eq(line.textContent, "", "listed: no extra line");
    eq([...list.querySelectorAll(".job")].map((n) => n.textContent), ["health-check", "offsite-sync"]);
    ok(list.querySelector(".count").textContent === "2:30:00", "counted at once, not a second later");
  }],

  ["a job explained: the other job's classes, gap signs, meets first", () => {
    const info = explain("five-hour-test", SCHEDULE);
    eq(info.cron, "0 */5 * * *");
    eq(info.pairs.map((p) => [p.self, p.other, p.gap, p.meets]),
       [["five-hour-test@05", "health-check", 300, true], ["five-hour-test@00", "health-check", 0, true]],
       "two pairs, none within the job, the gap seen from this job");
    eq(info.pairs.map((p) => [p.p, p.q, p.gcd]), [[1440, 5, 5], [1440, 5, 5]]);
    eq(explain("nothing", SCHEDULE), null);
  }],

  ["periods and class names for people", () => {
    eq(describeEvery(10), "every 10 min");
    eq(describeEvery(60), "every hour");
    eq(describeEvery(360), "every 6 h");
    eq(describeEvery(1440), "every day");
    eq(describeEvery(2880), "every 2 days");
    eq(describeEvery(10080), "every week");
    eq(className("five-hour-test@05"), "five-hour-test (05:00)");
    eq(className("db-backup"), "db-backup");
  }],

  ["the lanes' marks", () => {
    const d = lanesData(SCHEDULE, [["health-check", DAY0 + 5 * MIN + 1_000_000], ["health-check", DAY0 - 1],
                                   ["a", DAY0 + 1], ["five-hour-test", DAY0 + 300 * MIN]]);
    eq(d.jobs, ["health-check", "five-hour-test"]);
    eq(d.ticks, [[0, 0], [5, 0], [10, 0], [0, 1], [300, 1]]);
    eq(d.dots.map(([m, lane]) => [Math.round(m * 600) / 600, lane]), [[5 + 1 / 60, 0], [300, 1]],
       "yesterday's and unknown jobs' starts dropped");
    eq(d.links, [[0, 0, 1, 1]]);
    ok(d.heavy.has("five-hour-test") && !d.heavy.has("health-check"), "heavy");
  }],

  ["the bridges come from the revealed game's meetings, and the wheel opens only after a reveal", () => {
    const S = 1_795_809_606;                     // a second ending in ...06 of its minute
    eq(meetingSeconds({ meetings: [S, S + 12, S + 60, S + 72, S + 24] }), [6, 18, 30]);
    eq(meetingSeconds({ meetings: [] }), []);
    eq(meetingSeconds({}), []);
    eq(["lobby", "running", "guessing", "locked", "revealed", "discarded", null, undefined, "REVEALED"].map(wheelOpen),
       [false, false, false, false, true, false, false, false, false]);
  }],

  ["three hours from an hour before now, kept inside the day", () => {
    eq(windowOf("3h", 600.5), [540, 720]);
    eq(windowOf("3h", 20), [0, 180]);
    eq(windowOf("3h", 1430), [1260, 1440]);
    eq(windowOf("24h", 600), [0, 1440]);
  }],
];
