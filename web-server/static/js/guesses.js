// Everybody's answer to one question as a dot plot: one dot per answer, stacked over its value,
// from ten below to ten above the server's count; answers further off are gathered at the ends.
// The dots on the count itself are red (exactly right), and "you" marks this phone's answer.

const NS = "http://www.w3.org/2000/svg";
export const SPREAD = 10;

/** The answers in columns around the count. */
export function binGuesses(values, answer, spread = SPREAD) {
  const lo = Math.max(0, answer - spread);
  const hi = answer + spread;
  const n = new Map();
  for (let v = lo; v <= hi; v++) n.set(v, 0);
  let below = 0;
  let above = 0;
  for (const v of values) {
    if (v < lo) below++;
    else if (v > hi) above++;
    else n.set(v, n.get(v) + 1);
  }
  const columns = [];
  if (below) columns.push({ value: null, side: "below", label: `<${lo}`, n: below });
  for (const [value, count] of n) columns.push({ value, label: String(value), n: count });
  if (above) columns.push({ value: null, side: "above", label: `>${hi}`, n: above });
  return { answer, lo, hi, columns, total: values.length, exact: n.get(answer) || 0 };
}

/** The column of an answer, or -1. */
export function columnOf(bins, value) {
  if (value === null || value === undefined) return -1;
  if (value < bins.lo) return bins.columns.findIndex((c) => c.side === "below");
  if (value > bins.hi) return bins.columns.findIndex((c) => c.side === "above");
  return bins.columns.findIndex((c) => c.value === value);
}

/** A sentence about the plot, for screen readers and the note under it. */
export function summary(bins) {
  if (!bins.total) return "Nobody answered.";
  const one = bins.total === 1;
  return `${bins.exact} of ${bins.total} ${one ? "answer was" : "answers were"} exactly right.`;
}

function el(name, attrs, parent) {
  const node = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  parent?.append(node);
  return node;
}

export class GuessPlot {
  constructor(host) {
    this.host = host;
    this.bins = null;
    this.width = 0;
    globalThis.ResizeObserver && new ResizeObserver(() => {
      if (this.bins && this.host.clientWidth && this.host.clientWidth !== this.width) this.render();
    }).observe(host);
  }

  set(bins, mine = null) {
    this.bins = bins;
    this.mine = mine;
    this.render();
  }

  render() {
    const { columns, answer } = this.bins;
    const width = (this.width = this.host.clientWidth || 320);
    const plot = 120;                          // the axis line; dots stack up from it
    const colW = (width - 8) / columns.length;
    const most = Math.max(1, ...columns.map((c) => c.n));
    const r = Math.max(1.6, Math.min(7, colW / 2 - 1, (plot - 6) / (2 * most)));
    const step = 2 * r + (r > 3 ? 1 : 0.4);
    const svg = el("svg", { width, height: plot + 44, viewBox: `0 0 ${width} ${plot + 44}`, "aria-hidden": "true" });
    const mine = columnOf(this.bins, this.mine);
    columns.forEach((col, i) => {
      const cx = 4 + colW * (i + 0.5);
      for (let k = 0; k < col.n; k++) {
        el("circle", { cx, cy: plot - 1.5 - r - k * step, r, class: col.value === answer ? "d-dot d-exact" : "d-dot" }, svg);
      }
      const nextToEnd = columns[i - 1]?.value === null || columns[i + 1]?.value === null;
      const labelled = col.value === null || col.value === answer || ((col.value - answer) % 5 === 0 && !nextToEnd);
      if (labelled) {
        const text = el("text", { x: cx, y: plot + 13, "text-anchor": "middle",
                                  class: col.value === answer ? "d-label d-answer" : "d-label" }, svg);
        text.textContent = col.label;
      }
      if (i === mine) {
        el("path", { d: `M ${cx} ${plot + 21} l 4 6 h -8 Z`, class: "d-you" }, svg);
        const you = el("text", { x: cx, y: plot + 39, "text-anchor": "middle", class: "d-label d-you-label" }, svg);
        you.textContent = "you";
      }
    });
    el("line", { x1: 4, y1: plot, x2: width - 4, y2: plot, class: "d-axis" }, svg);
    this.host.replaceChildren(svg);
  }
}
