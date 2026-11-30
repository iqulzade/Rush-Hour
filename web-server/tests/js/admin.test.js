import { ACTIONS, answersLine, askText, checks, clockText, groupPin, hint, nextAction, qrViewBox, resultCells,
         resultColumns, timerView, warnings, windowText } from "/admin/admin-view.js";
import { eq, ok } from "./assert.js";

const M0 = 1_795_809_600 + 15 * 3600 + 52 * 60;  // Sat 28 Nov 2026 15:52:00 Baku, in seconds

/** An /api/admin/status as the app sends it, in Lobby with everything ready. */
function status(changes = {}) {
  return {
    type: "admin", game_id: 7, state: "lobby", pin: "048213", players: 3, answers: { 1: 0, 2: 0 },
    start_us: null, stop_us: null, deadline_us: null, window: null,
    clock: { ok: true, offset_ms: 0.2134, age_s: 12.4, limit_ms: 1.0 },
    watermark_us: 1, watermark_lag_s: 0.9, counts_final: false, warning: null, late_warning: null,
    late_starts: [], start_refused: null,
    can: { new_game: false, start: true, stop: false, reveal: false, discard: true },
    ingest: { connected: true, alive: true, heartbeat_age_s: 0.4 },
    ...changes,
  };
}

export const tests = [
  ["the big timer: up while Running, down to the lock with the game's length, then the length", () => {
    const start = (M0 + 6) * 1e6 + 700_000, stop = start + 62_400_000, deadline = stop + 30_000_000;
    const ms = (us) => us / 1000;
    eq(timerView(status(), ms(start)), null, "Lobby: no timer");
    eq(timerView(status({ state: "running", start_us: start }), ms(start) + 61_999),
       { label: "Running for", value: "1:01", note: "" }, "whole seconds since Start, counting up");
    eq(timerView(status({ state: "guessing", start_us: start, stop_us: stop, deadline_us: deadline }), ms(stop) + 5_200),
       { label: "Answers close in", value: "0:25", note: "The game ran for 1:02." });
    eq(timerView(status({ state: "guessing", start_us: start, stop_us: stop, deadline_us: deadline }), ms(deadline) + 900).value,
       "0:00", "never below 0:00");
    for (const state of ["locked", "revealed", "discarded"]) {
      eq(timerView(status({ state, start_us: start, stop_us: stop, deadline_us: deadline }), ms(deadline) + 60_000),
         { label: "The game ran for", value: "1:02", note: "" }, state);
    }
    eq(timerView(status({ state: "discarded", start_us: start }), ms(start) + 9_000), null, "discarded before Stop");
  }],

  ["one main button per state, none while the deadline runs", () => {
    eq(["lobby", "running", "guessing", "locked", "revealed", "discarded"].map(nextAction),
       ["start", "stop", null, "reveal", "new-game", "new-game"]);
    eq(ACTIONS.filter((a) => a.ask).map((a) => a.act), ["new-game", "discard"], "the two that ask first");
    eq(ACTIONS.map((a) => a.can), ["start", "stop", "reveal", "new_game", "discard"], "the server's can fields");
  }],

  ["the PIN in two halves for the projector", () => {
    eq(groupPin("048213"), "048 213");
    eq(groupPin(""), "");
    eq(groupPin(null), "");
  }],

  ["what to do now, and why Start waits", () => {
    ok(hint(status()).includes("press Start"));
    ok(hint(status({ start_refused: "Start needs ..." })).includes("waits for the checks"));
    ok(hint(status({ state: "running" })).includes("Stop"));
    ok(hint(status({ state: "locked", can: { reveal: false } })).includes("Waiting"));
    ok(hint(status({ state: "locked", can: { reveal: true } })).includes("press Reveal"));
    eq(hint(status({ state: "unknown" })), "");
  }],

  ["the checks: all fine in Lobby", () => {
    eq(checks(status()).map((c) => [c.name, c.ok]),
       [["Clock", true], ["NATS", true], ["job-agent", true], ["Watermark", true]]);
    eq(checks(status())[0].text, "+0.213 ms from 10.13.2.4 (limit 1 ms), measured 12 s ago");
  }],

  ["the checks: what fails, and the watermark hidden while A, B and C are secret", () => {
    const bad = checks(status({ clock: { ok: false, offset_ms: -1.5, age_s: 3, limit_ms: 1 },
                                ingest: { connected: false, alive: false, heartbeat_age_s: null },
                                watermark_lag_s: 12.0 }));
    eq(bad.map((c) => c.ok), [false, false, false, false]);
    ok(bad[0].text.startsWith("-1.500 ms"), bad[0].text);
    eq(bad[2].text, "no heartbeat yet");
    const running = checks(status({ state: "running", watermark_lag_s: null }));
    eq(running.at(-1), { name: "Watermark", ok: null, word: "hidden", text: "hidden while A, B and C are secret" });
    const locked = checks(status({ state: "locked", watermark_lag_s: null, stop_us: 1, counts_final: true }));
    eq(locked.map((c) => c.name), ["Clock", "NATS", "job-agent", "Watermark", "Counts"]);
    eq(locked.at(-1).ok, true);
    const counting = (state) => checks(status({ state, watermark_lag_s: null, stop_us: 1, counts_final: false })).at(-1);
    eq([counting("guessing").ok, counting("guessing").word], [null, "wait"], "not final a few seconds after Stop: wait");
    eq(counting("locked").ok, false, "in Locked it holds up Reveal");
    eq(checks(status({ clock: {}, ingest: {} }))[0].text, "offset to 10.13.2.4 not measured yet");
  }],

  ["the server's warnings, word for word, and the counted seconds", () => {
    eq(warnings(status({ start_refused: "A", late_warning: "B", warning: "C" })), ["A", "B", "C"]);
    eq(warnings(status()), []);
    eq(windowText(status()), "after Stop");
    eq(windowText(status({ state: "revealed", window: [M0 + 8, M0 + 68] })), "15:52:08 to 15:53:07, 60 s");
    eq(windowText(status({ state: "revealed", window: [M0 + 8, M0 + 8] })), "no whole second");
    eq(windowText(status({ state: "discarded", window: [M0 + 8, M0 + 68] })), "15:52:08 to 15:53:07, 60 s");
  }],

  ["before Reveal a projected admin page shows neither the counted seconds nor a second of the clock", () => {
    for (const state of ["running", "guessing", "locked"]) {
      eq(windowText(status({ state, window: [M0 + 8, M0 + 68] })), "shown at Reveal", state);
      eq(clockText((M0 + 7) * 1000 + 412, state), "15:52", state);
    }
    for (const state of ["lobby", "revealed", "discarded", undefined]) eq(clockText((M0 + 7) * 1000, state), "15:52:07");
  }],

  ["the board after Reveal: the right answers, then everybody, 16 to a column", () => {
    eq(answersLine({ q1: { log: 5, model: 5 }, q2: { log: 3, expected: 20 / 9 } }),
       [["Question 1", "5", "model 5"], ["Question 2", "3", "model expects 2.22"]]);
    eq(answersLine({ q1: { log: 4, model: 5 }, q2: { log: 2, expected: 2 } })[1][2], "model expects 2");
    eq(resultCells({ rank: 3, nickname: "Ayla", answer1: 5, answer2: null, total: 2900, answered_s: 12.437 }),
       ["3", "Ayla", "5", "–", "2,900", "12.437 s"]);
    eq(resultCells({ rank: 31, nickname: "Kamal", answer1: null, answer2: null, total: 0, answered_s: null }),
       ["31", "Kamal", "–", "–", "0", "–"]);
    const rows = Array.from({ length: 33 }, (_, i) => ({ rank: i + 1 }));
    eq(resultColumns(rows).map((c) => c.length), [16, 16, 1]);
    eq(resultColumns(rows)[1][0].rank, 17, "in rank order, column after column");
    eq(resultColumns([]), []);
  }],

  ["the questions before New game and Discard name the game", () => {
    ok(askText("discard", status()).startsWith("Discard game 7?"));
    ok(askText("discard", status()).includes("cannot be undone"));
    ok(askText("new-game", status({ state: "revealed" })).includes("results stay stored"));
    ok(askText("new-game", status({ state: "discarded" })).includes("after game 7"));
  }],

  ["the QR's view box keeps a quiet zone of four modules", () => {
    eq(qrViewBox(29), "-4 -4 37 37");
  }],
];
