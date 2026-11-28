// The page shell: tabs, the server clock in the top bar, the live stream's status, and the
// tabs' loops. The Game tab plugs into this in build step 5.4.

import { ServerClock, formatClock } from "./clock.js";
import { LiveTab } from "./live.js";
import { LiveStream, makeApi } from "./net.js";
import { TABS, parseHash } from "./route.js";

const clock = new ServerClock();
const api = makeApi(clock);
const $ = (selector) => document.querySelector(selector);
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;

const STATUS_TEXT = { connecting: "Connecting", live: "Live", reconnecting: "Reconnecting", lost: "Connection lost, retrying" };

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
    sessionStorage.setItem("rush.pin", pin);   // the Game tab fills it in
    history.replaceState(null, "", "#game");    // the PIN leaves the address bar
  }
  showTab(tab);
}

// ---- the Live tab and the stream -------------------------------------------------------

const liveTab = new LiveTab({ api, clock, reducedMotion });

function showStatus(status) {
  $(".dot").dataset.conn = status;
  $("#conn").textContent = STATUS_TEXT[status];
}

const live = new LiveStream("/stream/live", {
  types: ["snapshot", "state", "event"],
  clock,
  onMessage: (type, data) => liveTab.onMessage(type, data),
  onStatus: showStatus,
  onReopen: () => liveTab.load().catch(() => {}),
});

let hiddenAt = null;
document.addEventListener("visibilitychange", () => {
  if (document.hidden) hiddenAt = performance.now();
  else if (hiddenAt !== null && performance.now() - hiddenAt > 3000) live.wake();   // phones drop streams in the background
});
window.addEventListener("online", () => live.wake());
window.addEventListener("pageshow", (event) => { if (event.persisted) live.wake(); });

// ---- the loops: every server second, and every frame for the wheel's hand --------------

function second() {
  const now = clock.now();
  const el = $("#clock");
  el.textContent = formatClock(now);
  el.dateTime = new Date(now).toISOString();
  if (!$("#live").hidden) liveTab.second(now);
  setTimeout(second, 1000 - (now % 1000) + 5);   // just after the server's next whole second
}

function frame() {
  if (!$("#live").hidden) liveTab.frame(clock.now());
  requestAnimationFrame(frame);
}

// ---- start ----------------------------------------------------------------------------

window.addEventListener("hashchange", route);
route();
liveTab.load().catch(() => {});                 // also the first clock samples
live.open();
second();
requestAnimationFrame(frame);
