// Today, 17 jobs: one lane per job over the day, drawn with ECharts. Gray ticks where a job is
// scheduled, ink dots where it really started, a line joining the jobs that start in the same
// minute (red when a heavy job is among them) and a red line for now. No ECharts tooltip (it
// writes inline styles the page's CSP forbids): a hover or a tap fills the line under the chart.

import { formatClock, formatMinute } from "./clock.js";

const INK = "#262626";
const GRAPHITE = "#595959";
const STEEL = "#7f7f7f";        // scheduled ticks: 3.6:1 even on the fog lanes
const RAIL = "#d9d9d9";
const FOG = "#f2f2f2";
const PAPER = "#ffffff";
const SIGNAL = "#c00000";
const MONO = '"Courier Prime", "Courier New", monospace';
export const SPANS = { "3h": 180, "24h": 1440 };

let loading = null;

/** The chart library, loaded once and only when a chart is shown. */
export function loadECharts() {
  loading ||= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/static/vendor/echarts-6.1.0.min.js";
    script.onload = () => resolve(window.echarts);
    script.onerror = () => {
      loading = null;
      reject(new Error("the chart library did not load"));
    };
    document.head.append(script);
  });
  return loading;
}

/** The marks, from /api/schedule and today's starts ([job, ts_us] pairs). */
export function lanesData(schedule, starts) {
  const jobs = schedule.jobs.map((j) => j.job);
  const lane = new Map(jobs.map((job, i) => [job, i]));
  const day0 = schedule.day_start_us;
  return {
    jobs,
    heavy: new Set(schedule.jobs.filter((j) => j.heavy).map((j) => j.job)),
    ticks: schedule.jobs.flatMap((j, i) => j.today.map((m) => [m, i])),
    dots: starts.filter(([job, ts]) => lane.has(job) && ts >= day0).map(([job, ts]) => [(ts - day0) / 6e7, lane.get(job), ts]),
    links: schedule.shared.map((s) => {
      const lanes = s.jobs.map((job) => lane.get(job));
      return [s.minute, Math.min(...lanes), Math.max(...lanes), s.heavy ? 1 : 0];
    }),
  };
}

/** The widest lane label in pixels, as the canvas draws it (heavy jobs in bold). ECharts 6
    deprecates containLabel, and it measured too short: the longest names were cut. */
export function labelWidth(jobs, heavy) {
  const ctx = document.createElement("canvas").getContext("2d");
  return Math.max(0, ...jobs.map((job) => {
    ctx.font = `${heavy.has(job) ? "bold " : ""}11px ${MONO}`;
    return ctx.measureText(job).width;
  }));
}

/** [first, last] minute of the day shown: 3 hours from an hour before now, or the whole day. */
export function windowOf(span, nowMinute) {
  if (span === "24h") return [0, 1440];
  const lo = Math.max(0, Math.min(1440 - SPANS["3h"], Math.floor(nowMinute) - 60));
  return [lo, lo + SPANS["3h"]];
}

export class Lanes {
  constructor(el, readout, { onJob = () => {} } = {}) {
    Object.assign(this, { el, readout, onJob });
    this.span = "3h";
    this.chart = null;
    this.data = null;
    this.schedule = null;
    this.hint = readout.textContent;
  }

  async init() {
    const echarts = await loadECharts();
    await Promise.all([`11px ${MONO}`, `bold 11px ${MONO}`].map((f) => document.fonts?.load?.(f)?.catch(() => {})));
    this.chart = echarts.init(this.el, null, { renderer: "canvas" });
    this.chart.on("mouseover", (p) => this.show(p));
    this.chart.on("click", (p) => (p.componentType === "yAxis" ? this.onJob(p.value) : this.show(p)));
    this.chart.on("globalout", () => { this.readout.textContent = this.hint; });
    new ResizeObserver(() => this.chart.resize()).observe(this.el);
  }

  setData(schedule, starts, nowMs) {
    this.schedule = schedule;
    this.data = lanesData(schedule, starts);
    this.render(nowMs);
  }

  addStart(job, tsUs, nowMs) {
    if (!this.data) return;
    const i = this.data.jobs.indexOf(job);
    if (i < 0 || tsUs < this.schedule.day_start_us) return;
    this.data.dots.push([(tsUs - this.schedule.day_start_us) / 6e7, i, tsUs]);
    this.render(nowMs);
  }

  setSpan(span, nowMs) {
    this.span = span;
    this.render(nowMs);
  }

  render(nowMs) {
    if (!this.chart || !this.data) return;
    const now = (nowMs * 1000 - this.schedule.day_start_us) / 6e7;
    const [lo, hi] = windowOf(this.span, now);
    const inside = (m) => m >= lo && m <= hi;
    const { jobs, heavy } = this.data;
    this.chart.setOption({
      animation: false,
      textStyle: { fontFamily: MONO, color: INK },
      grid: { left: Math.ceil(labelWidth(jobs, heavy)) + 14, right: 14, top: 26, bottom: 18 },
      xAxis: {
        type: "value", position: "top", min: lo, max: hi, interval: this.span === "24h" ? 240 : 30,
        axisLabel: { formatter: (v) => formatMinute(v), color: GRAPHITE, fontSize: 11 },
        axisLine: { lineStyle: { color: RAIL } }, axisTick: { lineStyle: { color: RAIL } }, splitLine: { show: false },
      },
      yAxis: {
        type: "category", data: jobs, inverse: true, triggerEvent: true,
        axisLabel: { fontSize: 11, color: INK, formatter: (job) => (heavy.has(job) ? `{heavy|${job}}` : job),
                     rich: { heavy: { fontWeight: "bold", color: INK, fontFamily: MONO, fontSize: 11 } } },
        axisTick: { show: false }, axisLine: { show: false },
        splitArea: { show: true, areaStyle: { color: [PAPER, FOG] } },
      },
      series: [
        { type: "custom", name: "scheduled", data: this.data.ticks.filter(([m]) => inside(m)),
          encode: { x: 0, y: 1 }, z: 1,
          renderItem: (params, api) => {
            const [x, y] = api.coord([api.value(0), api.value(1)]);
            const h = api.size([0, 1])[1];
            return { type: "line", shape: { x1: x, y1: y - h * 0.3, x2: x, y2: y + h * 0.3 },
                     style: { stroke: STEEL, lineWidth: 1 } };
          } },
        { type: "custom", name: "together", data: this.data.links.filter(([m]) => inside(m)),
          encode: { x: 0, y: 1 }, z: 2,
          renderItem: (params, api) => {
            const [x, y1] = api.coord([api.value(0), api.value(1)]);
            const [, y2] = api.coord([api.value(0), api.value(2)]);
            return { type: "line", shape: { x1: x, y1, x2: x, y2 },
                     style: { stroke: api.value(3) ? SIGNAL : GRAPHITE, lineWidth: api.value(3) ? 2 : 1.25 } };
          } },
        { type: "scatter", name: "started", data: this.data.dots.filter(([m]) => inside(m)),
          encode: { x: 0, y: 1 }, z: 3, symbolSize: 7, itemStyle: { color: INK, borderColor: PAPER, borderWidth: 1 },
          markLine: { silent: true, symbol: "none", animation: false, data: inside(now) ? [{ xAxis: now }] : [],
                      lineStyle: { color: SIGNAL, width: 1.5, type: "solid" },
                      label: { show: true, formatter: "now", position: "end", color: SIGNAL, fontFamily: MONO, fontSize: 10 } } },
      ],
    }, { notMerge: true });
  }

  /** What a hovered or tapped mark means, in the line under the chart. */
  show(p) {
    if (!this.data || p.componentType !== "series") return;
    const job = this.data.jobs[p.value[1]];
    if (p.seriesName === "scheduled") {
      this.readout.textContent = `${job} is scheduled at ${formatMinute(p.value[0])}.`;
    } else if (p.seriesName === "started") {
      const ts = p.value[2];
      const minute = Math.floor(p.value[0]);
      const late = Math.round((ts - this.schedule.day_start_us) / 1e6 - minute * 60);
      this.readout.textContent = `${job} started at ${formatClock(ts / 1000)}, ${late} s into its minute ${formatMinute(minute)}.`;
    } else if (p.seriesName === "together") {
      const shared = this.schedule.shared.find((s) => s.minute === p.value[0]);
      this.readout.textContent = `${formatMinute(p.value[0])}: ${shared.jobs.join(", ")} start together`
        + (shared.heavy ? ", a heavy job among them." : ".");
    }
  }
}
