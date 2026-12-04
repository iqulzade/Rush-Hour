// The admin page, on this server only (127.0.0.1, never through Cloudflare). The token is typed
// once per browser tab and kept in sessionStorage, never in an address; every request sends it
// as a Bearer header. The status is read every second. The stage view is what the projector
// shows while the class joins: the QR, the PIN, the address and the number of players. The
// board is what it shows after Reveal: everybody's rank, answers, points and time, read from
// the public /api/results. While A, B and C are secret no time here shows its seconds.

import { ServerClock } from "/static/js/clock.js";
import { ACTIONS, STEPS, answersLine, askText, checks, clockText, groupPin, hint, nextAction, qrViewBox,
         resultCells, resultColumns, timerView, warnings, windowText } from "./admin-view.js";

const TOKEN_KEY = "rush.admin";
const NS = "http://www.w3.org/2000/svg";
const clock = new ServerClock();
const $ = (selector) => document.querySelector(selector);
const field = (name) => document.querySelector(`[data-f="${name}"]`);
const localNow = () => performance.timeOrigin + performance.now();

class AdminError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function call(method, path) {
  const t0 = localNow();
  let response;
  try {
    response = await fetch(path, {
      method, cache: "no-store", credentials: "omit",
      headers: { Accept: "application/json", Authorization: `Bearer ${sessionStorage.getItem(TOKEN_KEY) || ""}` },
    });
  } catch {
    throw new AdminError(0, "the app does not answer");
  }
  const t1 = localNow();
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (data && typeof data.server_time_us === "number") clock.sample(data.server_time_us, t0, t1);
  if (!response.ok) throw new AdminError(response.status, (data && (data.error || data.detail)) || `the app answered ${response.status}`);
  return data;
}

let status = null;
let qr = null;
let board = null;                                // /api/results of the revealed game
let boardLoading = false;
let busy = false;
let round = 0;                                   // one polling loop at a time: an old one stops

// ---- signing in ---------------------------------------------------------------------

function signedIn(on) {
  $("#signin").hidden = on;
  $("#console").hidden = !on;
  $("#signout").hidden = !on;
  round++;
  if (on) poll(round);
  else {
    status = null;
    qr = null;
    board = null;
    showConnection(null);
    $("#token").focus();
  }
}

function signinError(text) {
  const note = $("#token-error");
  note.textContent = text || "";
  note.hidden = !text;
  if (text) $("#token").setAttribute("aria-invalid", "true");
  else $("#token").removeAttribute("aria-invalid");
}

$("#signin").addEventListener("submit", async (event) => {
  event.preventDefault();
  const token = $("#token").value.trim();
  signinError(null);
  if (!token) return signinError("Type the admin token.");
  sessionStorage.setItem(TOKEN_KEY, token);
  try {
    status = await call("GET", "/api/admin/status");
    $("#token").value = "";
    signedIn(true);
  } catch (err) {
    sessionStorage.removeItem(TOKEN_KEY);
    signinError(err.status === 401 ? "That is not the admin token."
      : err.status === 429 ? "Too many wrong tokens from this computer: wait a minute."
        : `Could not sign in: ${err.message}.`);
  }
});

$("#signout").addEventListener("click", () => {
  sessionStorage.removeItem(TOKEN_KEY);
  signedIn(false);
});

// ---- the status, every second ------------------------------------------------------------

function showConnection(state) {
  $(".dot").dataset.conn = state || "connecting";
  $("#conn").textContent = { live: "Connected", lost: "The app does not answer" }[state] || "Connecting";
}

async function poll(mine) {
  if (mine !== round) return;                    // signed out, or in again: a newer loop runs
  try {
    const fresh = await call("GET", "/api/admin/status");
    if (mine !== round) return;
    status = fresh;
    showConnection("live");
    render();
    if (!qr || qr.game_id !== status.game_id) loadQr();
  } catch (err) {
    if (mine !== round) return;
    if (err.status === 401) {
      sessionStorage.removeItem(TOKEN_KEY);
      signedIn(false);
      signinError("The app no longer takes this token. Sign in again.");
      return;
    }
    showConnection("lost");
  }
  setTimeout(() => poll(mine), 1000);
}

async function loadQr() {
  try {
    qr = await call("GET", "/api/admin/qr");
    for (const name of ["qr-small", "qr-big"]) drawQr(field(name), qr);
    const link = field("link");
    link.href = qr.link;
    link.textContent = new URL(qr.link).host;
    field("address").textContent = new URL(qr.link).host;
  } catch {
    qr = null;                                   // asked again with the next status
  }
}

function drawQr(svg, code) {
  svg.setAttribute("viewBox", qrViewBox(code.size));
  const back = document.createElementNS(NS, "rect");
  for (const [k, v] of Object.entries({ x: -4, y: -4, width: code.size + 8, height: code.size + 8, class: "qr-light" })) back.setAttribute(k, String(v));
  const dark = document.createElementNS(NS, "path");
  dark.setAttribute("d", code.path);
  dark.setAttribute("class", "qr-dark");
  svg.replaceChildren(back, dark);
}

function render() {
  const s = status;
  const at = STEPS.indexOf(s.state);
  field("game").textContent = String(s.game_id);
  field("state").textContent = s.state.charAt(0).toUpperCase() + s.state.slice(1);
  document.querySelectorAll("#console .route [data-step]").forEach((step, i) => {
    step.classList.toggle("done", at >= 0 && i < at);
    if (i === at) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  });
  $("#console .route").classList.toggle("is-void", s.state === "discarded");
  field("hint").textContent = hint(s);
  const next = nextAction(s.state);
  for (const { act, can } of ACTIONS) {
    const button = $(`[data-act="${act}"]`);
    button.disabled = busy || !s.can?.[can];
    button.classList.toggle("primary", act === next);
  }
  field("pin").textContent = groupPin(s.pin);
  field("players").textContent = String(s.players);
  field("answers-1").textContent = String(s.answers?.["1"] ?? 0);
  field("answers-2").textContent = String(s.answers?.["2"] ?? 0);
  field("window").textContent = windowText(s);
  field("checks").replaceChildren(...checks(s).map(({ name, ok, word, text }) => {
    const li = document.createElement("li");
    const mark = document.createElement("span");
    mark.className = `mark ${ok === null ? "is-hidden" : ok ? "is-ok" : "is-bad"}`;
    mark.textContent = ok === null ? word : ok ? "OK" : "check";
    const label = document.createElement("b");
    label.textContent = name;
    li.append(mark, label, ` ${text}`);
    return li;
  }));
  field("warnings").replaceChildren(...warnings(s).map((text) => {
    const li = document.createElement("li");
    li.textContent = text;
    return li;
  }));
  const joining = s.state === "lobby" || s.state === "running";
  field("stage-pin").textContent = groupPin(s.pin);
  field("stage-players").textContent = String(s.players);
  field("stage-players-word").textContent = s.players === 1 ? "player has" : "players have";
  field("stage-closed").hidden = joining;
  $(".stage-join").hidden = !joining;
  const revealed = s.state === "revealed";
  if (revealed && board?.game_id !== s.game_id) loadBoard();
  field("show-results").disabled = !(revealed && board?.game_id === s.game_id);
  if (!revealed && !$("#board").hidden) showBoard(false);       // a new game: the old list goes
  second();
}

/** Every second: the clock in the bar and the big timer (up while Running, then down to the lock). */
function second() {
  const now = clock.now();
  $("#clock").textContent = clockText(now, status?.state);
  const timer = status ? timerView(status, now) : null;
  field("timer").hidden = !timer;
  if (timer) {
    field("timer-label").textContent = timer.label;
    field("timer-value").textContent = timer.value;
    field("timer-note").textContent = timer.note;
  }
}
setInterval(second, 1000);

// ---- the buttons ---------------------------------------------------------------------------

function ask(act) {
  const dialog = $("#confirm");
  $("#confirm-text").textContent = askText(act, status);
  field("confirm-yes").textContent = act === "discard" ? "Discard the game" : "Start a new game";
  return new Promise((resolve) => {
    const answer = (yes) => {
      field("confirm-yes").onclick = field("confirm-no").onclick = dialog.oncancel = null;
      dialog.close();
      resolve(yes);
    };
    field("confirm-yes").onclick = () => answer(true);
    field("confirm-no").onclick = () => answer(false);
    dialog.oncancel = (event) => {
      event.preventDefault();
      answer(false);
    };
    dialog.showModal();
    field("confirm-no").focus();               // the safe choice has the focus
  });
}

for (const { act, label, ask: asks } of ACTIONS) {
  $(`[data-act="${act}"]`).addEventListener("click", async () => {
    if (busy || !status) return;
    if (asks && !(await ask(act))) return;
    busy = true;
    render();
    const note = field("action");
    try {
      status = await call("POST", `/api/admin/${act}`);
      note.textContent = `${label}: done at ${clockText(clock.now(), status.state)}.`;
      note.classList.remove("is-error");
    } catch (err) {
      note.textContent = `${label} was refused: ${err.message}.`;
      note.classList.add("is-error");
    } finally {
      busy = false;
      if (status) render();
    }
  });
}

// ---- the stage view ------------------------------------------------------------------------

// Leaves full screen, if the page is in it, then runs `next`. While an element is in full
// screen, Chrome focuses nothing outside it, so the focus has to wait for the exit.
function leaveFullscreen(next) {
  if (!document.fullscreenElement) return next();
  document.exitFullscreen().catch(() => {}).finally(next);
}

function showStage(on) {
  $("#stage").hidden = !on;
  if (on) {
    $("#stage").requestFullscreen?.().catch(() => {});    // the window may stay as it is
    field("close-stage").focus();
    return;
  }
  leaveFullscreen(() => field("show-stage").focus());     // back where the presenter was
}

field("show-stage").addEventListener("click", () => showStage(true));
field("close-stage").addEventListener("click", () => showStage(false));

// ---- the board: everybody after Reveal -------------------------------------------------------

async function loadBoard() {
  if (boardLoading) return;
  boardLoading = true;
  try {
    board = await call("GET", "/api/results");
    drawBoard();
    if (status) render();
  } catch {
    board = null;                                // asked again with the next status
  } finally {
    boardLoading = false;
  }
}

function drawBoard() {
  field("board-game").textContent = String(board.game_id);
  field("board-answers").replaceChildren(...answersLine(board).map(([question, right, model]) => {
    const li = document.createElement("li");
    const count = document.createElement("b");
    count.className = "right num";
    count.textContent = right;
    li.append(`${question}: `, count, ` (${model})`);
    return li;
  }));
  field("board-columns").replaceChildren(...resultColumns(board.leaderboard || []).map((rows) => {
    const table = document.createElement("table");
    const head = table.createTHead().insertRow();
    for (const text of ["#", "Nickname", "1", "2", "Points", "Time"]) {
      const th = document.createElement("th");
      th.scope = "col";
      th.textContent = text;
      head.append(th);
    }
    const body = table.createTBody();
    for (const row of rows) {
      const tr = body.insertRow();
      resultCells(row).forEach((text, i) => {
        const cell = document.createElement(i === 1 ? "th" : "td");
        if (i === 1) cell.scope = "row";
        else cell.className = "num";
        cell.textContent = text;
        tr.append(cell);
      });
    }
    return table;
  }));
}

function showBoard(on) {
  $("#board").hidden = !on;
  if (on) {
    $("#board").requestFullscreen?.().catch(() => {});
    field("close-board").focus();
    return;
  }
  leaveFullscreen(() => field("show-results").focus());
}

field("show-results").addEventListener("click", () => showBoard(true));
field("close-board").addEventListener("click", () => showBoard(false));

document.addEventListener("fullscreenchange", () => {
  if (document.fullscreenElement) return;        // Esc left full screen: close what was shown
  if (!$("#stage").hidden) showStage(false);
  if (!$("#board").hidden) showBoard(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (!$("#stage").hidden) showStage(false);
  if (!$("#board").hidden) showBoard(false);
});

// ---- start ----------------------------------------------------------------------------------

signedIn(Boolean(sessionStorage.getItem(TOKEN_KEY)));
second();
