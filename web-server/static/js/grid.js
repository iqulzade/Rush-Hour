// Every counted second of a revealed game: one row per minute, one column per second, a lane
// each for A, B and C. A and B in the same second are joined in red; a C start in a second with
// A or B is ringed; seconds outside the counted window are gray. All marks come from the
// results (/api/results): nothing here knows where they fall.

import { formatClock, formatHM } from "./clock.js";

const NS = "http://www.w3.org/2000/svg";
const US = 1_000_000;
const JOBS = ["a", "b", "c"];
export const HINT = "Tap a second to read it.";

/** The grid's rows from /api/results: every second of the minutes the window touches. */
export function gridData(results) {
  const { S, E } = results.window;
  const at = new Map();                          // second -> the stamps that fall in it, by job
  for (const job of JOBS) {
    for (const ts of results.timeline?.[job] || []) {
      const s = Math.floor(ts / US);
      if (!at.has(s)) at.set(s, { a: [], b: [], c: [] });
      at.get(s)[job].push(ts);
    }
  }
  const meet = new Set(results.meetings || []);
  const hit = new Set((results.c_hits || []).map((ts) => Math.floor(ts / US)));
  const rows = [];
  if (E > S) {
    for (let m = Math.floor(S / 60); m <= Math.floor((E - 1) / 60); m++) {
      const cells = [];
      for (let i = 0; i < 60; i++) {
        const s = m * 60 + i;
        cells.push({ s, counted: s >= S && s < E, ...(at.get(s) || { a: [], b: [], c: [] }),
                     meet: meet.has(s), hit: hit.has(s) });
      }
      rows.push({ minute: m, cells });
    }
  }
  return {
    S, E, rows,
    meetings: [...meet].sort((x, y) => x - y),
    hits: [...hit].sort((x, y) => x - y),
    meetSeconds: [...new Set([...meet].map((s) => s % 60))].sort((x, y) => x - y),
  };
}

const millis = (ts) => `.${String(Math.floor(ts / 1000) % 1000).padStart(3, "0")}`;

export function listOf(items) {
  return items.length < 3 ? items.join(" and ") : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`;
}

/** One second in words, for the line under the grid. */
export function describeSecond(cell) {
  const time = formatClock(cell.s * 1000);
  if (!cell.counted) return `${time}: not counted.`;
  const started = JOBS.filter((job) => cell[job].length)
    .map((job) => `${job.toUpperCase()} (${cell[job].map(millis).join(", ")})`);
  if (!started.length) return `${time}: no start.`;
  if (started.length > 1) return `${time}: ${listOf(started)} started in the same second.`;
  return cell.c.length ? `${time}: ${started[0]} started, with neither A nor B.` : `${time}: ${started[0]} started.`;
}

function el(name, attrs, parent) {
  const node = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  parent?.append(node);
  return node;
}

function label(parent, x, y, content, cls, anchor = "middle") {
  const node = el("text", { x, y, class: cls, "text-anchor": anchor, "dominant-baseline": "central" }, parent);
  node.textContent = content;
  return node;
}

export class SecondsGrid {
  constructor(host, readout) {
    this.host = host;
    this.readout = readout;
    this.data = null;
    this.L = null;
    this.selected = null;                        // [row, column]
    host.addEventListener("pointerdown", (event) => this.pick(event));
    host.addEventListener("pointermove", (event) => { if (event.pointerType === "mouse") this.pick(event); });
    host.addEventListener("keydown", (event) => this.key(event));
    globalThis.ResizeObserver && new ResizeObserver(() => {
      if (this.data && this.host.clientWidth && this.host.clientWidth !== this.L?.width) this.render();
    }).observe(host);
  }

  set(data) {
    this.data = data;
    this.selected = null;
    this.readout.textContent = HINT;
    this.render();
  }

  layout() {
    const width = this.host.clientWidth || 320;
    const gutter = 16;                           // the lane letters
    const cw = (width - gutter) / 60;
    const lane = Math.round(Math.min(14, Math.max(11, cw * 1.25)));
    const head = 18;                             // each minute's time above its lanes
    const gap = 10;
    const axis = 14;                             // the seconds 0, 10, ... on top
    const rowH = head + 3 * lane;
    return { width, gutter, cw, lane, head, gap, axis, rowH, height: axis + this.data.rows.length * (rowH + gap) };
  }

  render() {
    if (!this.data) return;
    const L = (this.L = this.layout());
    const x = (i) => L.gutter + i * L.cw;
    const svg = el("svg", { width: L.width, height: L.height, viewBox: `0 0 ${L.width} ${L.height}`, "aria-hidden": "true" });
    for (const s of [0, 10, 20, 30, 40, 50]) label(svg, x(s) + L.cw / 2, 7, String(s), "g-axis");
    this.data.rows.forEach((row, r) => {
      const top = L.axis + r * (L.rowH + L.gap);
      const lanes = top + L.head;
      label(svg, L.gutter, top + 9, formatHM(row.minute * 60_000), "g-minute", "start");
      JOBS.forEach((job, k) => label(svg, L.gutter - 5, lanes + (k + 0.5) * L.lane, job.toUpperCase(), "g-lane", "end"));
      for (let i = 0; i < 60;) {                  // the seconds that do not count, as runs
        if (row.cells[i].counted) { i++; continue; }
        const from = i;
        while (i < 60 && !row.cells[i].counted) i++;
        el("rect", { x: x(from), y: lanes, width: (i - from) * L.cw, height: 3 * L.lane, class: "g-out" }, svg);
      }
      for (let s = 0; s <= 60; s += 10) el("line", { x1: x(s), y1: lanes, x2: x(s), y2: lanes + 3 * L.lane, class: "g-guide" }, svg);
      const inset = Math.max(0.6, L.cw * 0.14);
      const w = L.cw - 2 * inset;
      const h = L.lane - 2 * inset;
      row.cells.forEach((cell, i) => {
        const x0 = x(i) + inset;
        if (cell.meet) {
          el("rect", { x: x0, y: lanes + inset, width: w, height: L.lane + h, class: "g-meet" }, svg);
        } else {
          if (cell.a.length) el("rect", { x: x0, y: lanes + inset, width: w, height: h, class: "g-mark" }, svg);
          if (cell.b.length) el("rect", { x: x0, y: lanes + L.lane + inset, width: w, height: h, class: "g-mark" }, svg);
        }
        if (cell.c.length) {
          const y0 = lanes + 2 * L.lane + inset;
          el("rect", { x: x0, y: y0, width: w, height: h, class: "g-mark" }, svg);
          if (cell.hit) el("rect", { x: x0 - 1.4, y: y0 - 1.4, width: w + 2.8, height: h + 2.8, class: "g-ring" }, svg);
        }
      });
    });
    this.sel = el("rect", { class: "g-sel", display: "none" }, svg);
    this.host.replaceChildren(svg);
    this.showSelection();
  }

  pick(event) {
    if (!this.L || !this.data.rows.length) return;
    const box = this.host.getBoundingClientRect();
    const col = Math.floor((event.clientX - box.left - this.L.gutter) / this.L.cw);
    const r = Math.floor((event.clientY - box.top - this.L.axis) / (this.L.rowH + this.L.gap));
    if (col >= 0 && col < 60 && r >= 0 && r < this.data.rows.length) this.select(r, col);
  }

  select(r, col) {
    this.selected = [r, col];
    this.readout.textContent = describeSecond(this.data.rows[r].cells[col]);
    this.showSelection();
  }

  showSelection() {
    if (!this.sel) return;
    if (!this.selected) return this.sel.setAttribute("display", "none");
    const [r, col] = this.selected;
    const L = this.L;
    const lanes = L.axis + r * (L.rowH + L.gap) + L.head;
    for (const [k, v] of Object.entries({ x: L.gutter + col * L.cw - 1, y: lanes - 2, width: L.cw + 2,
                                         height: 3 * L.lane + 4, display: "inline" })) this.sel.setAttribute(k, v);
  }

  /** Arrow keys move the selection: left and right by a second, up and down by a minute. */
  key(event) {
    const move = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -60, ArrowDown: 60 }[event.key];
    if (!move || !this.data?.rows.length) return;
    event.preventDefault();
    const last = this.data.rows.length * 60 - 1;
    let at;
    if (this.selected) at = Math.min(last, Math.max(0, this.selected[0] * 60 + this.selected[1] + move));
    else at = this.data.rows[0].cells.findIndex((c) => c.counted);
    this.select(Math.floor(at / 60), at % 60);
  }
}

/** The counted seconds that matter, as text: for the list under the grid. */
export function describeList(data) {
  const times = (seconds) => seconds.map((s) => formatClock(s * 1000)).join(", ") || "none";
  return [
    `A and B in the same second (${data.meetings.length}): ${times(data.meetings)}.`,
    `C with A or B (${data.hits.length}): ${times(data.hits)}.`,
  ];
}
