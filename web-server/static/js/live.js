// The Live tab: the one-minute wheel (A, B, C), the next rush hours, today's lanes of the 17
// jobs and one job explained. Data: /api/schedule and /api/starts, then the live stream.

import { Board } from "./board.js";
import { formatMinute } from "./clock.js";
import { explain, renderExplain } from "./explain.js";
import { Lanes } from "./lanes.js";
import { Wheel } from "./wheel.js";

/** Whether the wheel shows A, B and C: only once a game is revealed. The server keeps them
    secret from Start to Reveal (rule 4); the page keeps them hidden before Start too, because a
    minute of watching would show A and B starting together 5 times and give question 1 away. */
export function wheelOpen(state) {
  return state === "revealed";
}

/** The seconds of the minute (0-59) in which A and B started together in the revealed game,
    from /api/results: the data shows them, no constant in this page knows them. */
export function meetingSeconds(results) {
  return [...new Set((results.meetings || []).map((s) => s % 60))].sort((x, y) => x - y);
}

const CAPTION = {
  hidden: "A, B and C stay hidden until a game is revealed. They keep running on the server.",
  open: "Each start of A, B or C is stamped on its second and fades over one turn of the hand. " +
        "Red: the seconds in which A and B started together during the game.",
};

export class LiveTab {
  constructor({ api, clock, reducedMotion }) {
    Object.assign(this, { api, clock });
    const $ = (s) => document.querySelector(s);
    this.wheel = new Wheel($("#wheel"), { reducedMotion });
    this.wheel.setHidden(true);                // until the state is known to be Revealed
    this.wheelDesc = $("#wheel-desc");
    this.caption = $("#wheel-caption");
    this.board = new Board($("#next-list"), $("#next-heavy"));
    this.lanes = new Lanes($("#lanes"), $("#lanes-readout"), { onJob: (job) => this.pick(job) });
    this.select = $("#job-select");
    this.panel = $("#explain");
    this.table = $("#shared-table tbody");
    this.schedule = null;
    this.state = null;
    this.reloading = false;
    this.lastNowLine = 0;

    for (const button of document.querySelectorAll("#live [data-span]")) {
      button.addEventListener("click", () => {
        for (const b of document.querySelectorAll("#live [data-span]")) b.setAttribute("aria-pressed", String(b === button));
        this.lanes.setSpan(button.dataset.span, this.clock.now());
      });
    }
    this.select.addEventListener("change", () => this.pick(this.select.value));
    this.lanesReady = this.lanes.init().catch(() => {
      $("#lanes-readout").textContent = "The chart could not load; the table below has the same rush hours.";
    });
  }

  /** (Re)load everything the tab shows: at the start, after a reconnect, on a new day. */
  async load() {
    const [schedule, starts] = await Promise.all([this.api.get("/api/schedule"), this.api.get("/api/starts")]);
    this.schedule = schedule;
    this.board.render(schedule.next, schedule.next_heavy, this.clock.now());
    this.fillJobs(schedule);
    this.fillTable(schedule);
    if (!this.wheel.hidden) for (const [job, ts] of starts.game || []) this.stampOnce(job, ts);
    await this.lanesReady;
    this.lanes.setData(schedule, starts.project, this.clock.now());
  }

  stampOnce(job, tsUs) {
    if (!this.wheel.stamps.some((s) => s.job === job && s.tsUs === tsUs)) this.wheel.stamp(job, tsUs, this.clock.now());
  }

  onMessage(type, data) {
    if (type === "event") {
      if (data.kind === "game") this.stampOnce(data.job, data.ts_us);
      else this.lanes.addStart(data.job, data.ts_us, this.clock.now());
    } else if (type === "state" || type === "snapshot") {
      this.setState(type === "snapshot" ? data.state.state : data.state);
    }
  }

  async setState(state) {
    if (state === this.state) return;
    this.state = state;
    const open = wheelOpen(state);
    this.wheel.setHidden(!open);
    this.caption.textContent = open ? CAPTION.open : CAPTION.hidden;
    if (!open) return;
    let seconds = [];
    try {
      seconds = meetingSeconds(await this.api.get("/api/results"));
    } catch {
      // no bridges, the stamps still come
    }
    if (this.state !== state) return;          // moved on while asking
    this.wheel.setBridges(seconds);
    if (this.schedule) this.load().catch(() => {});                // the last minute's A, B, C
  }

  pick(job) {
    if (!this.schedule) return;
    this.select.value = job;
    renderExplain(this.panel, explain(job, this.schedule));
  }

  fillJobs(schedule) {
    const chosen = this.select.value;
    this.select.replaceChildren(new Option("Choose a job", ""),
                                ...schedule.jobs.map((j) => new Option(j.heavy ? `${j.job} (heavy)` : j.job, j.job)));
    if (chosen) this.pick(chosen);
  }

  fillTable(schedule) {
    this.table.replaceChildren(...schedule.shared.map((s) => {
      const tr = document.createElement("tr");
      for (const text of [formatMinute(s.minute), s.jobs.join(", "), s.heavy ? "yes" : ""]) {
        const td = document.createElement("td");
        td.textContent = text;
        tr.append(td);
      }
      return tr;
    }));
  }

  /** Every animation frame while the tab is shown. */
  frame(nowMs) {
    this.wheel.tick(nowMs);
  }

  /** Every second while the tab is shown. */
  second(nowMs) {
    if (!this.schedule) return;
    const begun = this.board.update(nowMs);
    const newDay = nowMs * 1000 >= this.schedule.day_start_us + 86_400e6;
    if ((begun || newDay) && !this.reloading) {
      this.reloading = true;
      this.load().catch(() => {}).finally(() => { this.reloading = false; });
    }
    if (nowMs - this.lastNowLine >= 15_000) {
      this.lastNowLine = nowMs;
      this.lanes.render(nowMs);
    }
    if (!this.wheel.hidden) {
      const { a, b, c } = this.wheel.counts();
      this.wheelDesc.textContent = `The last minute: A started ${a} times, B ${b} times, C ${c} times.`;
    } else {
      this.wheelDesc.textContent = "A, B and C stay hidden until a game is revealed.";
    }
  }
}
