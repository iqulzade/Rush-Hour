import { ACTIONS, askText, checks, groupPin, hint, nextAction, qrViewBox, warnings, windowText } from "/admin/admin-view.js";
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
    eq(windowText(status({ window: [M0 + 8, M0 + 68] })), "15:52:08 to 15:53:07, 60 s");
    eq(windowText(status({ window: [M0 + 8, M0 + 8] })), "no whole second");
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
