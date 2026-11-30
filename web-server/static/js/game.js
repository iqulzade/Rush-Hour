// The Game tab: joining, one view per state of the game, the countdown with the two answers
// (one Send for both), and the reveal (your result, the counts, the counted seconds, everybody's
// answers, everybody's rank and time). The server is the only authority (rule 5): this phone
// sends a join and two whole numbers; the state, the deadline, the counts and the scores all
// come from the server.

import { answeredText, formatClock, formatCountdown, formatElapsed, secondsAfter } from "./clock.js";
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

/** What one press sends: {send: [[question, value]], errors: {question: text}, form: text or null}.
    `texts` are the boxes' contents, `sent` the questions this phone has sent already. An empty box
    is left out (it scores 0), but a press needs at least one answer. */
export function readAnswers(texts, sent = {}) {
  const send = [];
  const errors = {};
  for (const q of ["1", "2"]) {
    if (sent[q]) continue;
    const text = String(texts[q] ?? "").trim();
    if (!text) continue;
    const value = parseAnswer(text);
    if (value === null) errors[q] = "Type a whole number from 0 to 9999.";
    else send.push([Number(q), value]);
  }
  const nothing = !send.length && !Object.keys(errors).length && !Object.keys(sent).length;
  return { send, errors, form: nothing ? "Type at least one answer." : null };
}

export { answeredText, formatElapsed };          // shared with the admin page (clock.js)

/** A time of day with milliseconds, e.g. "15:52:07.412". */
export function formatClockMs(ms) {
  return `${formatClock(ms)}.${String(Math.floor(ms) % 1000).padStart(3, "0")}`;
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
    this.rules = this.root.querySelector("#rules");
    this.said = this.root.querySelector("#game-said");
    this.state = null;                         // the public state from the server
    this.me = undefined;                       // /api/me: undefined until known, null if not joined
    this.results = null;
    this.resultsFailed = false;
    this.view = null;
    this.epoch = 0;                            // counts state changes; an old request's answer is dropped
    this.closed = false;                       // the deadline has passed for this game's answers
    this.finalized = false;                    // the press was made: the answers are final
    this.sending = false;
    this.stamps = {};                          // question -> the server's receipt stamp (us) of what this page sent
    this.grid = new SecondsGrid(this.root.querySelector("#grid"), this.root.querySelector("#grid-readout"));
    this.plots = { 1: new GuessPlot(this.root.querySelector("#guesses-1")), 2: new GuessPlot(this.root.querySelector("#guesses-2")) };
    this.views.join.addEventListener("submit", (event) => {
      event.preventDefault();
      this.join();
    });
    this.answers = this.root.querySelector("form.answers");
    this.answers.addEventListener("submit", (event) => {
      event.preventDefault();
      this.sendAnswers();
    });
    this.root.querySelector("#answer-1").addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;       // Enter in box 1 goes on to box 2, so that it
      event.preventDefault();                  // cannot send while box 2 is still empty
      this.root.querySelector("#answer-2").focus();
    });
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
    this.rules.hidden = !(state === "lobby" || state === "running");     // also under a join form
    this.renderRoute(state);
    this.awake.set(joined === true && AWAKE.has(state));
    if (this.view && this.view !== "loading" && view !== this.view) this.said.textContent = said(view, joined);
    this.view = view;
    const fill = { join: this.fillJoin, lobby: this.fillLobby, guessing: this.fillGuessing,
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

  /** A <time> slot: its text, and the moment for machines. */
  putTime(node, name, ms, text) {
    const t = this.slot(name, node);
    t.textContent = text;
    t.dateTime = new Date(ms).toISOString();
  }

  /** The counted seconds and the exact Start and Stop stay off the screen until the reveal, so
      question 1 cannot simply be read off and worked out (the "Running for" timer stays). */
  fillGuessing() {
    const st = this.state;                     // "Running for" as it stood at Stop, also for a phone that missed it
    if (st.start_us && st.stop_us) {
      this.slot("ran", this.views.guessing).textContent = formatElapsed((st.stop_us - st.start_us) / 1000);
    }
    const given = this.me?.answers || {};
    for (const q of ["1", "2"]) {
      const box = this.box(q);
      if (given[q] !== undefined && !box.dataset.sent) this.markSent(box, given[q], null);
    }
    if (Object.keys(given).length && !this.finalized && !this.sending) this.finalize();   // sent before a reload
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

    const win = r.window;                      // the counted seconds: first shown here, at the reveal
    this.putTime(node, "from", win.S * 1000, formatClock(win.S * 1000));
    this.putTime(node, "to", (win.E - 1) * 1000, formatClock((win.E - 1) * 1000));
    this.slot("seconds", node).textContent = String(win.seconds);
    this.putTime(node, "start-at", win.start_us / 1000, formatClockMs(win.start_us / 1000));
    this.putTime(node, "stop-at", win.stop_us / 1000, formatClockMs(win.stop_us / 1000));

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
                      row.answer1 ?? "–", row.answer2 ?? "–", points.format(row.total), answeredText(row.answered_s)];
      values.forEach((text, i) => {
        const td = document.createElement(i === 1 ? "th" : "td");
        if (i === 1) td.scope = "row";
        else td.className = "num";
        td.textContent = String(text);
        tr.append(td);
      });
      return tr;
    }));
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
      this.storage?.setItem(PIN_KEY, pin);                 // every game has this PIN: the next join form keeps it
      this.me = { type: "me", joined: true, nickname: joined.nickname, game_id: joined.game_id, current: true, answers: {} };
      nickInput.value = "";                                // refilled from this.me for the next game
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

  /** The box of question q ("1" or "2"): its label, input and note line. */
  box(q) {
    return this.answers.querySelector(`.answer[data-q="${q}"]`);
  }

  /** The line under an answer: text, or a list of text and nodes. */
  note(box, content, error = false) {
    const note = box.querySelector(".field-note");
    note.replaceChildren(...[].concat(content));
    note.classList.toggle("is-error", error);
    const input = box.querySelector("input");
    if (error) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  }

  /** The line under the button. */
  formNote(text, error = false) {
    const note = this.answers.querySelector(".form-note");
    note.textContent = text;
    note.classList.toggle("is-error", error);
  }

  /** One press sends every filled box at once (an empty one scores 0); then the answers are final. */
  async sendAnswers() {
    if (this.sending || this.finalized || this.closed) return;
    const sent = Object.fromEntries(["1", "2"].filter((q) => this.box(q).dataset.sent).map((q) => [q, true]));
    const texts = Object.fromEntries(["1", "2"].map((q) => [q, this.box(q).querySelector("input").value]));
    const { send, errors, form } = readAnswers(texts, sent);
    for (const q of ["1", "2"]) if (!sent[q]) this.note(this.box(q), errors[q] || "", Boolean(errors[q]));
    this.formNote(form || "", Boolean(form));
    const invalid = ["1", "2"].find((q) => errors[q]) || (form ? "1" : null);
    if (invalid) return this.box(invalid).querySelector("input").focus();
    if (!send.length) return this.finalize();           // the rest went before; an empty box stays empty
    const button = this.answers.querySelector("button");
    this.sending = true;
    button.disabled = true;
    for (const [q] of send) this.note(this.box(String(q)), "Sending…");
    const taken = await Promise.all(send.map(([q, value]) => this.sendOne(String(q), value)));
    this.sending = false;
    if (taken.every(Boolean)) this.finalize();
    else {
      button.disabled = this.closed;                     // after the deadline its box says "Time is up"
      this.formNote(this.closed ? "" : "Not everything was sent: press again.", !this.closed);
    }
  }

  /** One answer; true once the server holds it (sent now, or from this phone before). */
  async sendOne(q, value) {
    const box = this.box(q);
    try {
      const sent = await this.api.post("/api/answer", { question: Number(q), value });
      this.markSent(box, sent.value, sent.received_us);
      if (this.me) this.me = { ...this.me, answers: { ...this.me.answers, [q]: sent.value } };
      return true;
    } catch (err) {
      const problem = answerProblem(err);
      if (problem !== "already") {
        this.note(box, problem, true);
        return false;
      }
      const me = await this.fetchMe().catch(() => null);  // sent before, from this phone: show what counts
      if (me) this.me = me;
      const given = me?.answers?.[q];
      if (given !== undefined) this.markSent(box, given, null);
      else this.note(box, "This question is already answered.", true);
      return true;
    }
  }

  /** A box whose answer the server holds. receivedUs: the server's stamp, if this page sent it. */
  markSent(box, value, receivedUs) {
    box.dataset.sent = "1";
    if (receivedUs) this.stamps[box.dataset.q] = receivedUs;
    const input = box.querySelector("input");
    input.value = String(value);
    input.readOnly = true;
    this.note(box, "Sent. This answer is final.");
  }

  /** The player's time, one for the press: the later stamp of what was sent, the one that ranks,
      cut to the millisecond as the results show it. "" if a stamp is not known here (sent before
      a reload, or from another tab): the results show it then. */
  timeLine() {
    const stamps = ["1", "2"].filter((q) => this.box(q).dataset.sent).map((q) => this.stamps[q]);
    const stop = this.state?.stop_us;
    if (!stamps.length || !stamps.every(Boolean) || !stop) return "";
    const seconds = secondsAfter(Math.max(...stamps), stop);
    return `Your time: ${answeredText(seconds)} after Stop. With the same points, the earlier time ranks first.`;
  }

  /** After the press: the answers are final, and an empty box stays without one. */
  finalize() {
    this.finalized = true;
    this.answers.querySelector("button").hidden = true;
    for (const q of ["1", "2"]) {
      const box = this.box(q);
      if (box.dataset.sent) continue;
      const input = box.querySelector("input");
      input.value = "";
      input.disabled = true;
      this.note(box, "No answer: 0 points.");
    }
    this.formNote(this.timeLine());
  }

  resetAnswers() {
    this.finalized = false;
    this.stamps = {};
    for (const q of ["1", "2"]) {
      const box = this.box(q);
      delete box.dataset.sent;
      const input = box.querySelector("input");
      input.value = "";
      input.readOnly = false;
      input.disabled = false;
      this.note(box, "");
    }
    const button = this.answers.querySelector("button");
    button.hidden = false;
    button.disabled = false;
    this.formNote("");
  }

  /** The deadline passed: what was not sent can no longer be. */
  closeAnswers() {
    this.closed = true;
    this.answers.querySelector("button").disabled = true;
    if (this.finalized) return;
    for (const q of ["1", "2"]) {
      const box = this.box(q);
      if (box.dataset.sent) continue;
      box.querySelector("input").disabled = true;
      this.note(box, "Time is up: answers are closed.");
    }
    this.formNote("");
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
