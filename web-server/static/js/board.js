// Next rush hours: the next minutes in which two or more of the 17 jobs start together, each
// with a countdown, and below them the next one with a heavy job.

import { formatCountdown, formatHM } from "./clock.js";

function span(cls, text) {
  const node = document.createElement("span");
  node.className = cls;
  node.textContent = text;
  return node;
}

function time(atMs) {
  const node = document.createElement("time");
  node.className = "at num";
  node.dateTime = new Date(atMs).toISOString();
  node.textContent = formatHM(atMs);
  return node;
}

/** The jobs, each name kept on one line; lines break only between jobs. */
function jobs(names) {
  const node = span("jobs", "");
  names.forEach((name, i) => node.append(...(i ? [" · "] : []), span("job", name)));
  return node;
}

export class Board {
  constructor(list, heavyLine) {
    this.list = list;
    this.heavyLine = heavyLine;
    this.counts = [];                          // {atMs, node}
  }

  render(next, nextHeavy, nowMs = null) {
    this.counts = [];
    this.list.replaceChildren(...next.map((n) => {
      const li = document.createElement("li");
      li.append(time(n.at_us / 1000), jobs(n.jobs));
      if (n.heavy) li.append(span("heavy", "heavy job"));
      const count = span("count num", "");
      li.append(count);
      this.counts.push({ atMs: n.at_us / 1000, node: count });
      return li;
    }));
    this.heavyLine.replaceChildren();
    if (nextHeavy && !next.some((n) => n.at_us === nextHeavy.at_us)) {    // not already listed
      const count = span("count num", "");
      this.heavyLine.append("Next with a heavy job: ", time(nextHeavy.at_us / 1000), " ",
                            jobs(nextHeavy.jobs), ", in ", count);
      this.counts.push({ atMs: nextHeavy.at_us / 1000, node: count });
    }
    if (nowMs !== null) this.update(nowMs);
  }

  /** Update the countdowns. True once the first rush hour has begun: time to reload the list. */
  update(nowMs) {
    for (const { atMs, node } of this.counts) node.textContent = formatCountdown(atMs - nowMs);
    return this.counts.length > 0 && this.counts[0].atMs <= nowMs;
  }
}
