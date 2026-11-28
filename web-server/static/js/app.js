// The page shell: tabs, the server clock in the top bar, and the live stream's status.
// The Live and Game tabs plug into this in build steps 5.3 and 5.4.

import { ServerClock, formatClock } from "./clock.js";
import { LiveStream, makeApi } from "./net.js";
import { TABS, parseHash } from "./route.js";

const clock = new ServerClock();
const api = makeApi(clock);
const $ = (selector) => document.querySelector(selector);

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

// ---- the server clock in the top bar ---------------------------------------------------

function tick() {
  const now = clock.now();
  const el = $("#clock");
  el.textContent = formatClock(now);
  el.dateTime = new Date(now).toISOString();
  setTimeout(tick, 1000 - (now % 1000) + 5);   // just after the server's next whole second
}

// ---- the live stream -------------------------------------------------------------------

function showStatus(status) {
  $(".dot").dataset.conn = status;
  $("#conn").textContent = STATUS_TEXT[status];
}

const live = new LiveStream("/stream/live", {
  types: ["snapshot", "state", "event"],
  clock,
  onMessage: () => {},
  onStatus: showStatus,
  onReopen: () => api.get("/api/state").catch(() => {}),
});

let hiddenAt = null;
document.addEventListener("visibilitychange", () => {
  if (document.hidden) hiddenAt = performance.now();
  else if (hiddenAt !== null && performance.now() - hiddenAt > 3000) live.wake();   // phones drop streams in the background
});
window.addEventListener("online", () => live.wake());
window.addEventListener("pageshow", (event) => { if (event.persisted) live.wake(); });

// ---- start ----------------------------------------------------------------------------

window.addEventListener("hashchange", route);
route();
api.get("/api/state").catch(() => {});        // the first clock sample
live.open();
tick();
