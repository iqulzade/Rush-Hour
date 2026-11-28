// The Game tab: joining, one view per state of the game, the countdown with the two answers,
// and the reveal (your result, the counts, every counted second, everybody's answers, the top
// 10). The server is the only authority (rule 5): this phone sends a join and two whole
// numbers; the state, the deadline, the counts and the scores all come from the server.

import { formatClock, formatCountdown } from "./clock.js";
import { GuessPlot, binGuesses, summary } from "./guesses.js";
import { SecondsGrid, describeList, gridData, listOf } from "./grid.js";
import { ApiError } from "./net.js";
import { Awake } from "./wake.js";

export const STEPS = ["lobby", "running", "guessing", "locked", "revealed"];
const AWAKE = new Set(["running", "guessing", "locked"]);   // a sleeping phone would miss the countdown
export const PIN_KEY = "rush.pin";
const NICKNAME_MAX = 16;
const points = new Intl.NumberFormat("en");

/** What a screen reader hears when the view changes (the line of stops shows it to the eye). */
export function said(view, joined) {
  if (view === "guessing") {
    return joined ? "Stop was pressed. Answer now: the countdown has started."
                  : "Stop was pressed. Joining is closed; the results come at the reveal.";
  }
  return { join: "Joining is open.", lobby: "You're in. The game starts soon.", running: "The game is running.",
           locked: "Answers are in. The server is counting.", revealed: "The results are here.",
           discarded: "This game ended without results." }[view] || "";
}

/** Which view a state shows: while joining is open, a phone that has not joined sees the form;
    until the server has said whether this phone joined, "loading". */
export function pickView(state, joined) {
  if (!state) return "loading";
  if (state === "lobby" || state === "running") {
    if (joined === null) return "loading";
    if (!joined) return "join";
  }
  return state;
}

export function ordinal(n) {
  const tens = n % 100;
  if (tens >= 11 && tens <= 13) return `${n}th`;
  return `${n}${{ 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th"}`;
}

/** A nickname as the server counts its length: NFKC, runs of spaces as one. */
export function tidyNickname(raw) {
  return String(raw ?? "").normalize("NFKC").split(/\s+/u).filter(Boolean).join(" ");
}

/** A typed answer as a whole number from 0 to 9999, or null. */
export function parseAnswer(text) {
  const t = String(text ?? "").trim();
  return /^\d{1,4}$/.test(t) ? Number(t) : null;
}

/** A time of day with milliseconds, e.g. "15:52:07.412". */
export function formatClockMs(ms) {
  return `${formatClock(ms)}.${String(Math.floor(ms) % 1000).padStart(3, "0")}`;
}

/** Time since a moment, counting up in whole seconds: "1:05". */
export function formatElapsed(ms) {
  return formatCountdown(Math.floor(Math.max(0, ms) / 1000) * 1000);
}

/** Question 2's model value, an expected count: "20/9 ≈ 2.22", or "2". */
export function expectedText(q2) {
  const [n, d] = q2.expected_fraction || [q2.expected, 1];
  return d === 1 ? String(n) : `${n}/${d} ≈\u00a0${(n / d).toFixed(2)}`;   // "≈ 2.22" stays on one line
}

/** What to say about a refused join, and next to which field (null: under the button). */
export function joinProblem(err) {
  if (!(err instanceof ApiError)) return { field: null, text: "No connection to the server. Check your connection and try again." };
  if (err.status === 403) return { field: "pin", text: "That PIN does not match this game. Check the PIN on the screen." };
  if (err.status === 422) {
    const field = err.body?.fields?.[0]?.field;
    if (field === "pin") return { field: "pin", text: "Type the 6 digits of the PIN on the screen." };
    return { field: "nickname", text: "A nickname has 1 to 16 characters: letters, digits, spaces and - _ ." };
  }
  if (err.status === 409 && /nickname/.test(err.message)) return { field: "nickname", text: "That nickname is taken in this game. Choose another." };
  if (err.status === 409) return { field: null, text: "Joining is closed: the game has stopped." };
  if (err.status === 429) return { field: null, text: "Too many tries from your network. Wait a minute, then try again." };
  return { field: null, text: `The server did not take the join: ${err.message}.` };
}

/** What to say about a refused answer; "already" when the server holds one for this question. */
export function answerProblem(err) {
  if (!(err instanceof ApiError)) return "No connection to the server. Try again.";
  if (err.status === 409 && /already answered/.test(err.message)) return "already";
  if (err.status === 409) return "Time is up: answers are closed.";
  if (err.status === 401) return "This phone has not joined this game.";
  if (err.status === 422) return "Type a whole number from 0 to 9999.";
  if (err.status === 429) return "Too many tries. Wait a moment, then send again.";
  return `The server did not take the answer: ${err.message}.`;
}

export class GameTab {
  constructor({ api, clock, reducedMotion = false, onWantTab = () => {}, storage = globalThis.sessionStorage,
                awake = new Awake() }) {
    Object.assign(this, { api, clock, reducedMotion, onWantTab, storage, awake });
    this.root = document.querySelector("#game");
    this.views = Object.fromEntries([...this.root.querySelectorAll("[data-view]")].map((n) => [n.dataset.view, n]));
    this.steps = [...this.root.querySelectorAll("#route [data-step]")];
    this.barLeft = document.querySelector("#bar-left");
    this.said = this.root.querySelector("#game-said");
    this.state = null;                         // the public state from the server
    this.me = undefined;                       // /api/me: undefined until known, null if not joined
    this.results = null;
    this.resultsFailed = false;
    this.view = null;
    this.epoch = 0;                            // counts state changes; an old request's answer is dropped
    this.closed = false;                       // the deadline has passed for this game's answers
    this.grid = new SecondsGrid(this.root.querySelector("#grid"), this.root.querySelector("#grid-readout"));
    this.plots = { 1: new GuessPlot(this.root.querySelector("#guesses-1")), 2: new GuessPlot(this.root.querySelector("#guesses-2")) };
    this.views.join.addEventListener("submit", (event) => {
      event.preventDefault();
      this.join();
    });
    for (const form of this.root.querySelectorAll("form.answer")) {
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        this.answer(form);
      });
    }
  }

  /** true or false once the server has said whether this phone is in the current game; else null. */
  get joined() {
    if (this.me === undefined || !this.state) return null;
    return this.me !== null && this.me.game_id === this.state.game_id;
  }

  slot(name, node) {
    return node.querySelector(`[data-slot="${name}"]`);
  }

  /** This phone's player, or null when it has not joined (no cookie, or one the server refuses). */
  async fetchMe() {
    try {
      const me = await this.api.get("/api/me");
      return me.joined ? me : null;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return null;
      throw err;
    }
  }

  /** (Re)load everything: at the start and after the stream was reopened. */
  async load() {
    const [state, me] = await Promise.all([this.api.get("/api/state"), this.fetchMe().catch(() => undefined)]);
    if (me !== undefined) this.me = me;
    await this.setState(state, { quiet: true, force: true });
  }

  onMessage(type, data) {
    if (type === "snapshot") this.setState(data.state, { quiet: this.state === null });
    else if (type === "state") this.setState(data);
    else if (type === "players") this.setPlayers(data.count);
  }

  setPlayers(count) {
    if (!this.state || typeof count !== "number") return;
    this.state = { ...this.state, players: count };
    const lobby = this.views.lobby;
    this.slot("players", lobby).textContent = String(count);
    this.slot("players-word", lobby).textContent = count === 1 ? "player" : "players";
  }

  async setState(state, { quiet = false, force = false } = {}) {
    if (!state || !state.state) return;
    const before = this.state;
    const newGame = !before || before.game_id !== state.game_id;
    const moved = newGame || before.state !== state.state;
    this.state = state;
    if (!moved && !force) {
      this.setPlayers(state.players);
      return;
    }
    const epoch = ++this.epoch;
    if (newGame) {
      this.results = null;
      this.closed = false;
      this.resetAnswers();
    }
    if (this.me === undefined) {               // not known yet (the first request failed): ask again
      const me = await this.fetchMe().catch(() => undefined);
      if (epoch !== this.epoch) return;
      if (me !== undefined) this.me = me;
    }
    if (state.state === "revealed" && (!this.results || force)) {
      const [results, me] = await Promise.all([
        this.api.get("/api/results").catch(() => null),
        this.joined ? this.fetchMe().catch(() => this.me) : Promise.resolve(this.me),
      ]);
      if (epoch !== this.epoch) return;
      this.results = results;
      this.resultsFailed = results === null;
      this.me = me;
    }
    this.render();
    if (!quiet && this.joined && (state.state === "guessing" || state.state === "revealed")) this.onWantTab("game");
  }

  render() {
    const state = this.state?.state;
    const joined = this.joined;
    const view = pickView(state, joined);
    this.root.dataset.joined = String(joined === true);
    for (const [name, node] of Object.entries(this.views)) node.hidden = name !== view;
    this.renderRoute(state);
    this.awake.set(joined === true && AWAKE.has(state));
    if (this.view && this.view !== "loading" && view !== this.view) this.said.textContent = said(view, joined);
    this.view = view;
    const fill = { join: this.fillJoin, lobby: this.fillLobby, running: this.fillRunning, guessing: this.fillGuessing,
                   locked: this.fillLocked, revealed: this.fillRevealed }[view];
    fill?.call(this, this.views[view]);
    this.second(this.clock.now());
    this.frame(this.clock.now());
  }

  renderRoute(state) {
    const at = STEPS.indexOf(state);
    this.root.querySelector("#route").classList.toggle("is-void", state === "discarded");
    this.steps.forEach((step, i) => {
      step.classList.toggle("done", at >= 0 && i < at);
      if (i === at) step.setAttribute("aria-current", "step");
      else step.removeAttribute("aria-current");
    });
  }

  // ---- the views ----------------------------------------------------------------------

  /** A PIN from a scanned QR while the page is open: only the address after "#" changed, so
      nothing reloads and no view is drawn again. It goes into the form at once; the newest QR
      wins, also over a PIN typed or left there. */
  takePin(pin) {
    this.views.join.querySelector("#join-pin").value = pin;
    this.fieldError("pin", null);
  }

  fillJoin(node) {
    const pin = node.querySelector("#join-pin");
    const nickname = node.querySelector("#join-nickname");
    if (!pin.value) pin.value = this.storage?.getItem(PIN_KEY) || "";
    if (!nickname.value && this.me?.nickname) nickname.value = this.me.nickname;
    this.slot("again", node).hidden = !this.me;          // this phone played an earlier game
  }

  fillLobby(node) {
    this.slot("nickname", node).textContent = this.me.nickname;
    this.setPlayers(this.state.players);
  }

  fillRunning(node) {
    const started = this.slot("started", node);
    started.textContent = formatClock(this.state.start_us / 1000);
    started.dateTime = new Date(this.state.start_us / 1000).toISOString();
  }

  fillGuessing(node) {
    const { window: win, start_us: start, stop_us: stop } = this.state;
    const put = (name, ms, text) => {
      const t = this.slot(name, node);
      t.textContent = text;
      t.dateTime = new Date(ms).toISOString();
    };
    if (win) {
      put("from", win.S * 1000, formatClock(win.S * 1000));
      put("to", (win.E - 1) * 1000, formatClock((win.E - 1) * 1000));
      this.slot("seconds", node).textContent = String(win.seconds);
    }
    put("start-at", start / 1000, formatClockMs(start / 1000));
    put("stop-at", stop / 1000, formatClockMs(stop / 1000));
    for (const form of node.querySelectorAll("form.answer")) {
      const given = this.me?.answers?.[form.dataset.q];
      if (given !== undefined && !form.dataset.sent) this.markSent(form, given, null);
    }
  }

  fillLocked(node) {
    for (const q of ["1", "2"]) {
      const given = this.me?.answers?.[q];
      this.slot(`mine-${q}`, node).textContent = given === undefined ? "none" : String(given);
    }
  }

  fillRevealed(node) {
    const r = this.results;
    const wait = this.slot("results-wait", node);
    wait.hidden = Boolean(r);
    wait.textContent = this.resultsFailed
      ? "The results could not load. They load again when the connection is back."
      : "Loading the results.";
    this.slot("results", node).hidden = !r;
    if (!r) return;
    const me = this.joined ? this.me : null;
    const score = me?.score;
    if (score) {
      this.slot("rank", node).textContent = ordinal(score.rank);
      this.slot("of", node).textContent = String(this.state.players);
      this.slot("nickname", node).textContent = me.nickname;
      this.slot("total", node).textContent = points.format(score.total);
    }
    const yours = (q) => (me?.answers?.[q] === undefined ? "none" : String(me.answers[q]));
    const cells = {
      "q1-model": String(r.q1.model), "q1-log": String(r.q1.log), "q1-you": yours("1"),
      "q1-points": score ? points.format(score.score1) : "", "q2-model": expectedText(r.q2),
      "q2-log": String(r.q2.log), "q2-you": yours("2"), "q2-points": score ? points.format(score.score2) : "",
    };
    for (const [name, text] of Object.entries(cells)) this.slot(name, node).textContent = text;

    const differs = this.slot("differs", node);
    differs.hidden = !r.q1.differs;
    this.slot("late", node).replaceChildren(...(r.q1.differs ? lateLines(r) : []).map((text) => {
      const li = document.createElement("li");
      li.textContent = text;
      return li;
    }));

    const data = gridData(r);
    this.grid.set(data);
    this.slot("meet-line", node).textContent = data.meetings.length
      ? `A and B started in the same second ${data.meetings.length} ${data.meetings.length === 1 ? "time" : "times"}: at second ${listOf(data.meetSeconds.map(String))} of the minute. C started with A or B ${data.hits.length} ${data.hits.length === 1 ? "time" : "times"}.`
      : `A and B never started in the same second. C started with A or B ${data.hits.length} ${data.hits.length === 1 ? "time" : "times"}.`;
    this.slot("grid-list", node).replaceChildren(...describeList(data).map((text) => {
      const p = document.createElement("p");
      p.textContent = text;
      return p;
    }));

    for (const q of [1, 2]) {
      const bins = binGuesses(r.guesses?.[q] || [], q === 1 ? r.q1.log : r.q2.log);
      this.plots[q].set(bins, me?.answers?.[q] ?? null);
      this.root.querySelector(`#guesses-${q}`).setAttribute("aria-label", `Answers to question ${q}: ${summary(bins)}`);
      this.slot(`guesses-${q}-note`, node).textContent = summary(bins);
    }

    this.slot("top", node).replaceChildren(...(r.leaderboard || []).map((row) => {
      const tr = document.createElement("tr");
      const mine = score && row.rank === score.rank;
      if (mine) {
        tr.className = "is-you";
        tr.setAttribute("aria-current", "true");
      }
      const values = [String(row.rank), mine ? `${row.nickname} (you)` : row.nickname,
                      row.answer1 ?? "–", row.answer2 ?? "–", points.format(row.total)];
      values.forEach((text, i) => {
        const td = document.createElement(i === 1 ? "th" : "td");
        if (i === 1) td.scope = "row";
        else td.className = "num";
        td.textContent = String(text);
        tr.append(td);
      });
      return tr;
    }));
    const below = this.slot("below-top", node);
    below.hidden = !(score && score.rank > 10);
    if (score) below.textContent = `You: ${ordinal(score.rank)} of ${this.state.players}, ${points.format(score.total)} points.`;
  }

  // ---- joining ------------------------------------------------------------------------

  fieldError(field, text) {
    const input = this.views.join.querySelector(`#join-${field}`);
    const note = this.views.join.querySelector(`#join-${field}-error`);
    note.textContent = text || "";
    note.hidden = !text;
    if (text) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  }

  formError(text) {
    const note = this.views.join.querySelector(".form-error");
    note.textContent = text || "";
    note.hidden = !text;
  }

  async join() {
    if (this.joining) return;
    const form = this.views.join;
    const pinInput = form.querySelector("#join-pin");
    const nickInput = form.querySelector("#join-nickname");
    const button = form.querySelector("button[type=submit]");
    this.fieldError("pin", null);
    this.fieldError("nickname", null);
    this.formError(null);
    const pin = pinInput.value.replace(/\s+/g, "");      // the stage shows it as "123 456"
    const nickname = tidyNickname(nickInput.value);
    if (!/^\d{6}$/.test(pin)) this.fieldError("pin", "Type the 6 digits of the PIN on the screen.");
    if (!nickname || [...nickname].length > NICKNAME_MAX) this.fieldError("nickname", "Type a nickname of 1 to 16 characters.");
    const invalid = form.querySelector('[aria-invalid="true"]');
    if (invalid) {
      invalid.focus();
      return;
    }
    this.joining = true;
    button.disabled = true;
    button.textContent = "Joining…";
    try {
      const joined = await this.api.post("/api/join", { pin, nickname });
      this.storage?.removeItem(PIN_KEY);
      this.me = { type: "me", joined: true, nickname: joined.nickname, game_id: joined.game_id, current: true, answers: {} };
      nickInput.value = "";
      pinInput.value = "";
      this.render();
    } catch (err) {
      const problem = joinProblem(err);
      if (problem.field) {
        this.fieldError(problem.field, problem.text);
        (problem.field === "pin" ? pinInput : nickInput).focus();
      } else {
        this.formError(problem.text);
      }
    } finally {
      this.joining = false;
      button.disabled = false;
      button.textContent = "Join";
    }
  }

  // ---- answering ----------------------------------------------------------------------

  /** The line under an answer: text, or a list of text and nodes. */
  note(form, content, error = false) {
    const note = form.querySelector(".field-note");
    note.replaceChildren(...[].concat(content));
    note.classList.toggle("is-error", error);
    const input = form.querySelector("input");
    if (error) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  }

  async answer(form) {
    if (form.dataset.sent || form.dataset.sending || this.closed) return;
    const q = Number(form.dataset.q);
    const input = form.querySelector("input");
    const button = form.querySelector("button");
    const value = parseAnswer(input.value);
    if (value === null) {
      this.note(form, "Type a whole number from 0 to 9999.", true);
      input.focus();
      return;
    }
    form.dataset.sending = "1";
    button.disabled = true;
    this.note(form, "Sending…");
    try {
      const sent = await this.api.post("/api/answer", { question: q, value });
      this.markSent(form, sent.value, sent.received_us);
      if (this.me) this.me = { ...this.me, answers: { ...this.me.answers, [q]: sent.value } };
    } catch (err) {
      const problem = answerProblem(err);
      if (problem === "already") {             // sent before, from this phone: show what counts
        const me = await this.fetchMe().catch(() => null);
        if (me) this.me = me;
        const given = me?.answers?.[q];
        if (given !== undefined) this.markSent(form, given, null);
        else this.note(form, "This question is already answered.", true);
      } else {
        this.note(form, problem, true);
        button.disabled = this.closed;
      }
    } finally {
      delete form.dataset.sending;
    }
  }

  markSent(form, value, receivedUs) {
    form.dataset.sent = "1";
    const input = form.querySelector("input");
    input.value = String(value);
    input.readOnly = true;
    form.querySelector("button").hidden = true;
    if (!receivedUs) return this.note(form, "Sent. This answer is final.");
    const at = document.createElement("time");
    at.textContent = formatClockMs(receivedUs / 1000);
    at.dateTime = new Date(receivedUs / 1000).toISOString();
    this.note(form, ["Sent at ", at, ". This answer is final."]);
  }

  resetAnswers() {
    for (const form of this.root.querySelectorAll("form.answer")) {
      delete form.dataset.sent;
      const input = form.querySelector("input");
      input.value = "";
      input.readOnly = false;
      input.disabled = false;
      const button = form.querySelector("button");
      button.hidden = false;
      button.disabled = false;
      this.note(form, "");
    }
  }

  /** The deadline passed: what was not sent can no longer be. */
  closeAnswers() {
    this.closed = true;
    for (const form of this.root.querySelectorAll("form.answer")) {
      if (form.dataset.sent) continue;
      form.querySelector("input").disabled = true;
      form.querySelector("button").disabled = true;
      this.note(form, "Time is up: answers are closed.");
    }
  }

  // ---- every second, every frame --------------------------------------------------------

  second(nowMs) {
    const st = this.state;
    if (!st) return;
    if (this.view === "running" && st.start_us) {
      this.slot("since", this.views.running).textContent = formatElapsed(nowMs - st.start_us / 1000);
    }
    const guessing = this.view === "guessing" && st.deadline_us;
    if (guessing) {
      const left = st.deadline_us / 1000 - nowMs;
      this.slot("left", this.views.guessing).textContent = formatCountdown(left);
      this.barLeft.firstElementChild.textContent = formatCountdown(left);
      if (left <= 0 && !this.closed) this.closeAnswers();
      if (this.reducedMotion) this.bar(nowMs);
    }
    this.barLeft.hidden = !(guessing && this.joined && !this.closed);   // in sight while the keyboard is open
  }

  frame(nowMs) {
    if (this.view === "guessing" && !this.reducedMotion) this.bar(nowMs);
  }

  /** The bar under the countdown: full at Stop, empty at the deadline. */
  bar(nowMs) {
    const st = this.state;
    if (!st.deadline_us || !st.stop_us) return;
    const total = (st.deadline_us - st.stop_us) / 1000;
    const left = Math.min(1, Math.max(0, (st.deadline_us / 1000 - nowMs) / total));
    this.slot("fill", this.views.guessing).style.transform = `scaleX(${left.toFixed(4)})`;
  }
}

/** Why question 1's model and log differ: the late stamps and the scheduled seconds left empty. */
export function lateLines(results) {
  const lines = (results.late_stamps || []).map((x) =>
    `${x.job.toUpperCase()} due at ${formatClock(x.due_s * 1000)}, stamped ${formatClockMs(x.ts_us / 1000)}: ${(x.delay_us / 1e6).toFixed(3)} s late.`);
  for (const x of results.missing || []) {
    lines.push(`${x.job.toUpperCase()} due at ${formatClock(x.due_s * 1000)}: no start stamped in that second.`);
  }
  return lines;
}
