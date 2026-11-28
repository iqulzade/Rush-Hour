// The one-minute wheel: 60 seconds around a dial, A on the outer ring, B in the middle, C
// inside. Each start of A, B or C is stamped onto its second as it arrives and fades over one
// turn, so the dial always shows the last minute. A thin red hand sweeps with the server
// clock. While hidden (live.js: until a game is revealed) the rings are hatched and empty, and
// only the hand moves.
// After Reveal red bridges join A and B at the seconds where they met (from the results).

const NS = "http://www.w3.org/2000/svg";
export const SIZE = 200;                       // the viewBox; the page scales it
const C0 = SIZE / 2;
export const RINGS = { a: 74, b: 58, c: 42 };  // radius of each job's ring
const TURN_MS = 60_000;
const STAMP_R = 3.6;
const EASE_OUT = "cubic-bezier(0.23, 1, 0.32, 1)";

/** [x, y] of second s (0 at the top, clockwise) on a circle of radius r. */
export function at(s, r) {
  const a = (s / 60) * 2 * Math.PI;
  return [C0 + r * Math.sin(a), C0 - r * Math.cos(a)];
}

/** The second of the minute in which a start stamped at tsUs falls (Baku is whole hours from UTC). */
export function secondOf(tsUs) {
  return Math.floor(tsUs / 1e6) % 60;
}

/** A stamp's opacity by its age: 1 when new, 0.15 one turn later. */
export function fade(ageMs) {
  return Math.max(0.15, 1 - 0.85 * Math.min(1, Math.max(0, ageMs) / TURN_MS));
}

function el(name, attrs = {}, parent = null) {
  const node = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if (parent) parent.append(node);
  return node;
}

export class Wheel {
  constructor(svg, { reducedMotion = false } = {}) {
    this.svg = svg;
    this.reducedMotion = reducedMotion;
    this.stamps = [];                          // {node, job, tsUs}
    this.hidden = false;
    svg.setAttribute("viewBox", `0 0 ${SIZE} ${SIZE}`);
    this.build();
  }

  build() {
    const svg = this.svg;
    const defs = el("defs", {}, svg);
    const hatch = el("pattern", { id: "hatch", width: 5, height: 5, patternUnits: "userSpaceOnUse",
                                   patternTransform: "rotate(45)" }, defs);
    el("line", { x1: 0, y1: 0, x2: 0, y2: 5, class: "hatch-line" }, hatch);

    el("circle", { cx: C0, cy: C0, r: 96, class: "dial" }, svg);
    for (let s = 0; s < 60; s++) {
      const [x1, y1] = at(s, s % 5 ? 92 : 88);
      const [x2, y2] = at(s, 96);
      el("line", { x1, y1, x2, y2, class: s % 5 ? "tick" : "tick tick-5" }, svg);
    }
    for (const s of [0, 15, 30, 45]) {
      const [x, y] = at(s, 82.5);
      const label = el("text", { x, y, class: "second", "text-anchor": "middle", "dominant-baseline": "central" }, svg);
      label.textContent = String(s);
    }
    for (const [job, r] of Object.entries(RINGS)) {
      el("circle", { cx: C0, cy: C0, r, class: "ring" }, svg);
    }
    this.shutter = el("path", { class: "shutter", "fill-rule": "evenodd",
      d: `M ${C0} ${C0 - 80} a 80 80 0 1 0 0.01 0 Z M ${C0} ${C0 - 36} a 36 36 0 1 0 0.01 0 Z` }, svg);
    for (const [job, r] of Object.entries(RINGS)) {           // under the stamps
      const [x, y] = at(59.2, r);
      const label = el("text", { x, y, class: "ring-label", "text-anchor": "middle", "dominant-baseline": "central" }, svg);
      label.textContent = job.toUpperCase();
    }
    this.bridges = el("g", { class: "bridges" }, svg);
    this.layer = el("g", { class: "stamps" }, svg);
    this.hand = el("line", { x1: C0, y1: C0 + 10, x2: C0, y2: 9, class: "hand" }, svg);
    el("circle", { cx: C0, cy: C0, r: 3, class: "cap" }, svg);
    this.setHidden(false);
  }

  /** A start of job "a", "b" or "c" stamped at tsUs. */
  stamp(job, tsUs, nowMs = null) {
    if (this.hidden || !(job in RINGS)) return;
    const [cx, cy] = at(secondOf(tsUs), RINGS[job]);
    const node = el("circle", { cx, cy, r: STAMP_R, class: `stamp stamp-${job}` }, this.layer);
    this.stamps.push({ node, job, tsUs });
    if (nowMs === null || nowMs - tsUs / 1000 < 2000) {        // only fresh ones are pressed in
      const frames = this.reducedMotion
        ? [{ opacity: 0 }, { opacity: 1 }]
        : [{ opacity: 0, transform: "scale(1.7)" }, { opacity: 1, transform: "scale(1)" }];
      node.animate?.(frames, { duration: this.reducedMotion ? 120 : 180, easing: EASE_OUT });
    }
  }

  /** Move the hand to nowMs, fade the stamps by age and drop those a turn old. */
  tick(nowMs) {
    const s = (nowMs / 1000) % 60;
    const deg = (this.reducedMotion ? Math.floor(s) : s) * 6;
    this.hand.setAttribute("transform", `rotate(${deg.toFixed(2)} ${C0} ${C0})`);
    this.stamps = this.stamps.filter(({ node, tsUs }) => {
      const age = nowMs - tsUs / 1000;
      if (age >= TURN_MS) {
        node.remove();
        return false;
      }
      node.setAttribute("opacity", fade(age).toFixed(2));
      return true;
    });
  }

  /** Counts of the stamps now on the dial, by job. */
  counts() {
    const out = { a: 0, b: 0, c: 0 };
    for (const { job } of this.stamps) out[job]++;
    return out;
  }

  setHidden(hidden) {
    this.hidden = hidden;
    this.shutter.setAttribute("display", hidden ? "inline" : "none");
    this.svg.classList.toggle("is-hidden", hidden);
    if (hidden) {
      for (const { node } of this.stamps) node.remove();
      this.stamps = [];
      this.setBridges([]);
    }
  }

  /** Red bridges between rings A and B at these seconds (after Reveal); [] removes them. None
      while hidden. */
  setBridges(seconds) {
    this.bridges.replaceChildren();
    if (this.hidden) return;
    for (const s of seconds) {
      const [x1, y1] = at(s, RINGS.b - 6);
      const [x2, y2] = at(s, RINGS.a + 6);
      el("line", { x1, y1, x2, y2, class: "bridge" }, this.bridges);
    }
  }
}
