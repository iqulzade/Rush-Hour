// The page shell: tabs, the server clock in the top bar, the streams' status, and the tabs'
// loops. The Live tab follows /stream/live, the Game tab /stream/game.

import { ServerClock, formatClock, formatHM } from "./clock.js";
import { GameTab } from "./game.js";
import { LiveTab } from "./live.js";
import { LiveStream, makeApi } from "./net.js";
import { TABS, parseHash } from "./route.js";

const clock = new ServerClock();
const api = makeApi(clock);
const $ = (selector) => document.querySelector(selector);
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;

const STATUS_TEXT = { connecting: "Connecting", live: "Live", reconnecting: "Reconnecting", lost: "Connection lost, retrying" };
const SECRET = new Set(["running", "guessing", "locked"]);    // no second of Start or Stop on the clock
const WORST = ["lost", "reconnecting", "connecting", "live"];

// ---- tabs -----------------------------------------------------------------------------

function showTab(tab) {
  for (const id of TABS) {
    $(`#${id}`).hidden = id !== tab;
    const link = $(`.tab[href="#${id}"]`);
    if (id === tab) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

function route() {
  const { tab, pin } = parseHash(location.hash);
  if (pin) {
    sessionStorage.setItem("rush.pin", pin);   // for a join form drawn later ...
    gameTab.takePin(pin);                       // ... and the one there now: an open page does not reload
    history.replaceState(null, "", "#game");    // the PIN leaves the address bar
  }
  showTab(tab);
}

/** The game wants a tab shown (the answers open, the results come): no new history entry. */
function wantTab(tab) {
  if (!$(`#${tab}`).hidden) return;
  history.replaceState(null, "", `#${tab}`);
  showTab(tab);
}

// ---- the tabs and their streams -------------------------------------------------------

const liveTab = new LiveTab({ api, clock, reducedMotion });
const gameTab = new GameTab({ api, clock, reducedMotion, onWantTab: wantTab });

const statuses = { live: null, game: null };

/** The dot shows the worse of the two streams: the page is live only when both are. */
function showStatus(stream, status) {
  statuses[stream] = status;
  const worst = WORST.find((s) => Object.values(statuses).includes(s)) || "connecting";
  $(".dot").dataset.conn = worst;
  $("#conn").textContent = STATUS_TEXT[worst];
}

const live = new LiveStream("/stream/live", {
  types: ["snapshot", "state", "event"],
  clock,
  onMessage: (type, data) => liveTab.onMessage(type, data),
  onStatus: (status) => showStatus("live", status),
  onReopen: () => liveTab.load().catch(() => {}),
});

const game = new LiveStream("/stream/game", {
  types: ["snapshot", "state", "players"],
  clock,
  onMessage: (type, data) => {
    gameTab.onMessage(type, data);                          // its state is set at once ...
    showClock();                                            // ... so Start never shows a second
  },
  onStatus: (status) => showStatus("game", status),
  onReopen: () => gameTab.load().then(() => showClock(), () => {}),
});

let hiddenAt = null;
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    hiddenAt = performance.now();
    return;
  }
  gameTab.awake.take();                                     // the browser dropped it while hidden
  if (hiddenAt !== null && performance.now() - hiddenAt > 3000) {           // phones drop streams in the background
    live.wake();
    game.wake();
  }
});
window.addEventListener("online", () => {
  live.wake();
  game.wake();
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) {
    live.wake();
    game.wake();
  }
});

// ---- the loops: every server second, and every frame for the wheel's hand and the countdown

/** The clock in the top bar: hours and minutes only during a game, so that question 1 cannot be
    worked out from the second of Start or Stop. Drawn every second and at once when the game's
    state changes. */
function showClock(now = clock.now()) {
  const el = $("#clock");
  const secret = SECRET.has(gameTab.state?.state);
  el.textContent = secret ? formatHM(now) : formatClock(now);
  el.dateTime = new Date(secret ? now - (now % 60_000) : now).toISOString();
}

function second() {
  const now = clock.now();
  showClock(now);
  if (!$("#live").hidden) liveTab.second(now);
  gameTab.second(now);                                      // also closes the answers at the deadline
  setTimeout(second, 1000 - (now % 1000) + 5);              // just after the server's next whole second
}

function frame() {
  const now = clock.now();
  if (!$("#live").hidden) liveTab.frame(now);
  if (!$("#game").hidden) gameTab.frame(now);
  requestAnimationFrame(frame);
}

// ---- start ----------------------------------------------------------------------------

window.addEventListener("hashchange", route);
route();
liveTab.load().catch(() => {});                 // also the first clock samples
gameTab.load().then(() => showClock(), () => {});
live.open();
game.open();
second();
requestAnimationFrame(frame);
