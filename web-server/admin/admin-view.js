// What the admin page shows, worked out from /api/admin/status: the next step, the checks,
// the warnings, the buttons. No requests here, so the browser tests can try every case.

import { formatClock } from "/static/js/clock.js";

export const STEPS = ["lobby", "running", "guessing", "locked", "revealed"];
const SECRET = new Set(["running", "guessing", "locked"]);          // A, B, C secret (rule 4)

/** The buttons, in the order they are used; the last two ask first. */
export const ACTIONS = [
  { act: "start", can: "start", label: "Start" },
  { act: "stop", can: "stop", label: "Stop" },
  { act: "reveal", can: "reveal", label: "Reveal" },
  { act: "new-game", can: "new_game", label: "New game", ask: true },
  { act: "discard", can: "discard", label: "Discard", ask: true },
];

/** The button for the usual next step, set as the main one; null while the deadline runs. */
export function nextAction(state) {
  return { lobby: "start", running: "stop", locked: "reveal", revealed: "new-game", discarded: "new-game" }[state] ?? null;
}

/** "123 456": the PIN in two halves, easy to read off a projector (the phones take spaces). */
export function groupPin(pin) {
  return /^\d{6}$/.test(pin || "") ? `${pin.slice(0, 3)} ${pin.slice(3)}` : (pin || "");
}

/** What the presenters do now. */
export function hint(status) {
  switch (status.state) {
    case "lobby":
      return status.start_refused
        ? "Show the join screen. Start waits for the checks below."
        : "Show the join screen; press Start once the class has joined.";
    case "running":
      return "Press Stop at any moment: the counted seconds end at the second in which you press it.";
    case "guessing":
      return "The phones are answering. The game locks by itself at the deadline.";
    case "locked":
      return status.can?.reveal ? "The counts are final: press Reveal." : "Waiting until the server's log holds every start up to Stop.";
    case "revealed":
      return "Show the results on the student page's Game tab. New game starts the next one.";
    case "discarded":
      return "This game ended without results. New game starts the next one.";
    default:
      return "";
  }
}

const signed = (x, digits) => `${x >= 0 ? "+" : "-"}${Math.abs(x).toFixed(digits)}`;

/** The checks, each {name, ok, text}: ok is true, false, or null with a word instead
    ("hidden", "wait") when there is nothing to judge yet. */
export function checks(status) {
  const clock = status.clock || {};
  const ingest = status.ingest || {};
  const out = [{
    name: "Clock",
    ok: Boolean(clock.ok),
    text: clock.offset_ms == null
      ? "offset to 10.13.2.4 not measured yet"
      : `${signed(clock.offset_ms, 3)} ms from 10.13.2.4 (limit ${clock.limit_ms} ms), measured ${Math.round(clock.age_s)} s ago`,
  }, {
    name: "NATS",
    ok: Boolean(ingest.connected),
    text: ingest.connected ? "connected" : "not connected",
  }, {
    name: "job-agent",
    ok: Boolean(ingest.alive),
    text: ingest.heartbeat_age_s == null ? "no heartbeat yet" : `last heartbeat ${ingest.heartbeat_age_s.toFixed(1)} s ago`,
  }];
  if (SECRET.has(status.state)) {
    out.push({ name: "Watermark", ok: null, word: "hidden", text: "hidden while A, B and C are secret" });
  } else if (status.watermark_lag_s != null) {
    out.push({ name: "Watermark", ok: status.watermark_lag_s <= 10, text: `${status.watermark_lag_s.toFixed(1)} s behind the clock` });
  }
  if (status.stop_us) {
    // Final a few seconds after Stop; only in Locked does a delay hold up Reveal.
    const ok = status.counts_final ? true : status.state === "locked" ? false : null;
    out.push({ name: "Counts", ok, word: "wait", text: status.counts_final ? "final" : "not final yet" });
  }
  return out;
}

/** The server's warnings, word for word: why Start waits, late starts, counts not final. */
export function warnings(status) {
  return [status.start_refused, status.late_warning, status.warning].filter(Boolean);
}

/** The counted seconds once Stop was pressed: "16:42:33 to 16:43:31, 59 s". */
export function windowText(status) {
  if (!status.window) return "after Stop";
  const [S, E] = status.window;
  return E > S ? `${formatClock(S * 1000)} to ${formatClock((E - 1) * 1000)}, ${E - S} s` : "no whole second";
}

/** The question before New game or Discard. */
export function askText(act, status) {
  if (act === "discard") {
    return `Discard game ${status.game_id}? It ends without results, and that cannot be undone.`;
  }
  return status.state === "revealed"
    ? `Start a new game? Game ${status.game_id}'s results stay stored; the phones move on to the new PIN.`
    : `Start a new game after game ${status.game_id}? The phones move on to the new PIN.`;
}

/** The SVG view box of a QR code of n modules with its quiet zone of 4 around it. */
export function qrViewBox(n) {
  return `-4 -4 ${n + 8} ${n + 8}`;
}
