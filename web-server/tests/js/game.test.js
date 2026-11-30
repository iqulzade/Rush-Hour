import { ApiError } from "/static/js/net.js";
import { formatElapsed, secondsAfter } from "/static/js/clock.js";
import { answerProblem, answeredText, expectedText, formatClockMs, joinProblem, lateLines,
         ordinal, parseAnswer, pickView, readAnswers, said, tidyNickname } from "/static/js/game.js";
import { GuessPlot, binGuesses, columnOf, summary } from "/static/js/guesses.js";
import { SecondsGrid, describeList, describeSecond, gridData } from "/static/js/grid.js";
import { Awake } from "/static/js/wake.js";
import { eq, ok } from "./assert.js";

const M0 = 1_795_809_600 + 15 * 3600 + 52 * 60;  // Sat 28 Nov 2026 15:52:00 Baku, in seconds
const S = M0 + 8;                                  // a game counted from 15:52:08 ...
const E = M0 + 68;                                 // ... up to 15:53:08, without it
const US = 1_000_000;

/** /api/results of that game, with A and B on their schedule and three C starts. */
function results() {
  const a = [], b = [];
  for (let s = S; s < E; s++) {
    if (s % 4 === 2) a.push(s * US + 4_000);
    if (s % 6 === 0) b.push(s * US + 10_000);
  }
  const c = [(M0 + 21) * US + 700_000, (M0 + 30) * US + 500_000, (M0 + 62) * US + 900_000];
  const meetings = a.map((ts) => Math.floor(ts / US)).filter((s) => b.some((t) => Math.floor(t / US) === s));
  return {
    window: { S, E, seconds: E - S }, timeline: { a, b, c }, meetings,
    c_hits: [c[1], c[2]], q1: { model: 5, log: 5, differs: false },
    q2: { expected: 2, expected_fraction: [2, 1], log: 2 },
  };
}

function host(width) {
  const node = document.createElement("div");
  node.style.width = `${width}px`;
  document.body.append(node);
  return node;
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

function fakeWakeLock({ refuse = false } = {}) {
  const api = { requests: 0, released: 0, last: null };
  api.request = async (type) => {
    api.requests++;
    if (refuse || type !== "screen") throw new Error("NotAllowedError");
    const listeners = {};
    const lock = {
      release: async () => {
        api.released++;
        listeners.release?.();
      },
      addEventListener: (name, fn) => { listeners[name] = fn; },
    };
    api.last = lock;
    return lock;
  };
  return api;
}

export const tests = [
  ["a view for every state; the join form only while joining is open", () => {
    eq(pickView(null, null), "loading");
    eq(pickView("lobby", null), "loading", "not known yet whether this phone joined");
    eq(pickView("lobby", false), "join");
    eq(pickView("running", false), "join");
    eq(pickView("lobby", true), "lobby");
    eq(pickView("running", true), "running");
    for (const state of ["guessing", "locked", "revealed", "discarded"]) {
      eq(pickView(state, false), state);
      eq(pickView(state, true), state);
    }
  }],

  ["every view has words for a screen reader; Stop says what to do, joined or not", () => {
    for (const view of ["join", "lobby", "running", "guessing", "locked", "revealed", "discarded"]) {
      ok(said(view, true).length > 10, view);
    }
    ok(said("guessing", true).includes("Answer now") && said("guessing", false).includes("Joining is closed"));
    eq(said("loading", false), "");
  }],

  ["ranks, nicknames and answers as the server will count them", () => {
    eq([1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 101, 111, 112].map(ordinal),
       ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "101st", "111th", "112th"]);
    eq(tidyNickname("  Ａyla   K "), "Ayla K", "NFKC, spaces collapsed");
    eq(tidyNickname(null), "");
    eq(["5", " 0012 ", "9999", "0"].map(parseAnswer), [5, 12, 9999, 0]);
    eq(["10000", "-1", "5.0", "", "1e3", "٣", null].map(parseAnswer), [null, null, null, null, null, null, null],
       "only whole numbers 0-9999 typed in ASCII digits");
  }],

  ["times with milliseconds, time since Start, question 2's expected value", () => {
    eq(formatClockMs((M0 + 7) * 1000 + 412.9), "15:52:07.412");
    eq(formatElapsed(65_900), "1:05", "counts up in whole seconds");
    eq(formatElapsed(-5), "0:00");
    eq(expectedText({ expected: 20 / 9, expected_fraction: [20, 9] }), "20/9 ≈\u00a02.22");
    eq(expectedText({ expected: 2, expected_fraction: [2, 1] }), "2");
  }],

  ["a refused join is told next to its field", () => {
    eq(joinProblem(new ApiError(403, "wrong PIN")).field, "pin");
    eq(joinProblem(new ApiError(422, "invalid request", { fields: [{ field: "pin", problem: "x" }] })).field, "pin");
    eq(joinProblem(new ApiError(422, "a nickname has 1 to 16 characters")).field, "nickname");
    const taken = joinProblem(new ApiError(409, "that nickname is taken in this game"));
    ok(taken.field === "nickname" && taken.text.includes("taken"), taken.text);
    const closed = joinProblem(new ApiError(409, "joining is closed: the game has stopped"));
    ok(closed.field === null && closed.text.includes("closed"), closed.text);
    eq(joinProblem(new ApiError(429, "rate limited")).field, null);
    ok(joinProblem(new TypeError("Failed to fetch")).text.includes("No connection"), "a network error");
  }],

  ["one press sends what is filled in: an empty box scores 0, but one answer is needed", () => {
    eq(readAnswers({ 1: " 5 ", 2: "12" }), { send: [[1, 5], [2, 12]], errors: {}, form: null }, "both");
    eq(readAnswers({ 1: "5", 2: "" }), { send: [[1, 5]], errors: {}, form: null }, "box 2 left empty");
    eq(readAnswers({ 1: "", 2: "3" }), { send: [[2, 3]], errors: {}, form: null }, "box 1 left empty");
    eq(readAnswers({ 1: "", 2: "  " }), { send: [], errors: {}, form: "Type at least one answer." });
    const bad = readAnswers({ 1: "5", 2: "two" });
    ok(bad.errors[2].includes("0 to 9999") && !bad.errors[1] && bad.form === null, JSON.stringify(bad));
    eq(readAnswers({ 1: "5", 2: "2" }, { 1: true }).send, [[2, 2]], "after a failed try, only what is left");
    eq(readAnswers({ 1: "5", 2: "" }, { 1: true }), { send: [], errors: {}, form: null }, "nothing left: final");
  }],

  ["a player's time: seconds from Stop to their answers, cut to the millisecond", () => {
    eq([12.123, 0, 3, 29.999].map(answeredText), ["12.123 s", "0.000 s", "3.000 s", "29.999 s"]);
    eq(answeredText(null), "–");
    const stop = 1_796_000_000_123_456;                 // server microseconds, as on the day
    eq(secondsAfter(stop + 1_234_567, stop), 1.234, "cut, not rounded: 1.234567 s");
    eq(secondsAfter(stop + 999, stop), 0, "under a millisecond");
    eq(secondsAfter(stop + 29_999_999, stop), 29.999);
    eq(answeredText(secondsAfter(stop + 12_345_000, stop)), "12.345 s", "the phone's line and the tables agree");
  }],

  ["a refused answer says why; one already stored is fetched, not retried", () => {
    eq(answerProblem(new ApiError(409, "question 1 is already answered")), "already");
    ok(answerProblem(new ApiError(409, "answers are taken only while guessing, before the deadline")).includes("Time is up"));
    ok(answerProblem(new ApiError(422, "invalid request")).includes("0 to 9999"));
    ok(answerProblem(new ApiError(401, "join this game first")).includes("not joined"));
    ok(answerProblem(new TypeError("Failed to fetch")).includes("No connection"));
  }],

  ["the reasons when question 1's model and log differ", () => {
    eq(lateLines({ late_stamps: [{ job: "b", due_s: M0 + 42, ts_us: (M0 + 43) * US + 12_000, delay_us: 1_012_000 }],
                   missing: [{ job: "b", due_s: M0 + 42 }] }),
       ["B due at 15:52:42, stamped 15:52:43.012: 1.012 s late.", "B due at 15:52:42: no start stamped in that second."]);
    eq(lateLines({}), []);
  }],

  ["the grid: one row per minute the window touches, the counted seconds marked", () => {
    const d = gridData(results());
    eq(d.rows.map((r) => r.minute), [M0 / 60, M0 / 60 + 1]);
    eq(d.rows[0].cells.map((c) => c.counted).indexOf(true), 8, "counting starts at :08");
    eq(d.rows[1].cells.map((c) => c.counted).lastIndexOf(true), 7, "and ends before :08 of the next minute");
    eq(d.meetings, [18, 30, 42, 54, 66].map((s) => M0 + s));
    eq(d.meetSeconds, [6, 18, 30, 42, 54], "the seconds of the minute, from the data");
    eq(d.hits, [M0 + 30, M0 + 62]);
    eq(gridData({ ...results(), window: { S, E: S, seconds: 0 } }).rows, [], "no counted second, no row");
  }],

  ["one second in words", () => {
    const [first, second] = gridData(results()).rows;
    eq(describeSecond(first.cells[30]), "15:52:30: A (.004), B (.010) and C (.500) started in the same second.");
    eq(describeSecond(first.cells[18]), "15:52:18: A (.004) and B (.010) started in the same second.");
    eq(describeSecond(first.cells[21]), "15:52:21: C (.700) started, with neither A nor B.");
    eq(describeSecond(first.cells[14]), "15:52:14: A (.004) started.");
    eq(describeSecond(first.cells[19]), "15:52:19: no start.");
    eq(describeSecond(first.cells[5]), "15:52:05: not counted.");
    eq(describeSecond(second.cells[2]), "15:53:02: A (.004) and C (.900) started in the same second.");
    eq(describeList(gridData(results())),
       ["A and B in the same second (5): 15:52:18, 15:52:30, 15:52:42, 15:52:54, 15:53:06.",
        "C with A or B (2): 15:52:30, 15:53:02."]);
  }],

  ["the grid draws the marks and reads a second out by keyboard", () => {
    const node = host(400);
    const readout = document.createElement("p");
    const grid = new SecondsGrid(node, readout);
    grid.set(gridData(results()));
    eq(node.querySelectorAll(".g-meet").length, 5, "A and B together");
    eq(node.querySelectorAll(".g-ring").length, 2, "C with A or B");
    eq(node.querySelectorAll(".g-out").length, 2, "one gray run in each row");
    node.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight" }));
    eq(readout.textContent, "15:52:08: no start.", "the first counted second");
    for (let i = 0; i < 10; i++) node.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight" }));
    eq(readout.textContent, "15:52:18: A (.004) and B (.010) started in the same second.");
    node.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown" }));
    eq(readout.textContent, "15:53:18: not counted.");
    ok(node.querySelector(".g-sel").getAttribute("display") === "inline", "the second is outlined");
    node.remove();
  }],

  ["everybody's answers in columns around the count", () => {
    const bins = binGuesses([5, 5, 4, 6, 25, 0], 5);
    eq([bins.lo, bins.hi, bins.total, bins.exact], [0, 15, 6, 2]);
    eq(bins.columns.length, 17, "0 to 15, then one column for the answers above");
    eq(bins.columns.at(-1), { value: null, side: "above", label: ">15", n: 1 });
    eq([columnOf(bins, 25), columnOf(bins, 4), columnOf(bins, null)], [16, 4, -1]);
    const far = binGuesses([1, 30], 20);
    eq(far.columns[0], { value: null, side: "below", label: "<10", n: 1 });
    eq(columnOf(far, 1), 0);
    eq(summary(bins), "2 of 6 answers were exactly right.");
    eq(summary(binGuesses([], 5)), "Nobody answered.");
    eq(summary(binGuesses([4], 5)), "0 of 1 answer was exactly right.");
  }],

  ["the dot plot: a dot per answer, the count's dots red, yours marked", () => {
    const node = host(320);
    new GuessPlot(node).set(binGuesses([5, 5, 4, 6, 25, 0], 5), 4);
    eq(node.querySelectorAll(".d-dot").length, 6);
    eq(node.querySelectorAll(".d-exact").length, 2);
    eq([...node.querySelectorAll(".d-you-label")].map((n) => n.textContent), ["you"]);
    ok([...node.querySelectorAll(".d-answer")].some((n) => n.textContent === "5"), "the count is labelled");
    node.remove();
  }],

  ["the screen stays on only while wanted, and asks again after the browser let go", async () => {
    const api = fakeWakeLock();
    let hidden = false;
    const awake = new Awake({ wakeLock: api, isHidden: () => hidden });
    awake.set(true);
    await tick();
    ok(awake.held, "held");
    awake.set(true);
    await tick();
    eq(api.requests, 1, "asked once");
    await api.last.release();                     // the browser lets go (the page was hidden)
    ok(!awake.held, "let go");
    hidden = true;
    await awake.take();
    eq(api.requests, 1, "not asked while hidden");
    hidden = false;
    await awake.take();
    ok(awake.held && api.requests === 2, "asked again once visible");
    awake.set(false);
    ok(!awake.held && api.released === 2, "dropped");
    const refusing = new Awake({ wakeLock: fakeWakeLock({ refuse: true }), isHidden: () => false });
    await refusing.take();
    refusing.set(true);
    await tick();
    ok(!refusing.held, "a refusal is no error");
    const none = new Awake({ wakeLock: undefined, isHidden: () => false });
    none.set(true);
    ok(!none.held, "no API, no error");
  }],

  ["a lock that comes after it stopped being wanted is given back", async () => {
    const api = fakeWakeLock();
    const awake = new Awake({ wakeLock: api, isHidden: () => false });
    awake.set(true);
    awake.set(false);                             // before the request was answered
    await tick();
    ok(!awake.held && api.released === 1, "released at once");
  }],
];
