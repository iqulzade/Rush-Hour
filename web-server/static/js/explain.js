// One job, explained: its cron line, its schedule as congruences t = a (mod p), and for every
// run class of another job the gcd rule: they meet if and only if gcd(p, q) divides the gap
// between their offsets, and then the next meeting (CRT, computed by the server's model).

import { formatHM } from "./clock.js";

/** A run class's name for people: "five-hour-test@05" -> "five-hour-test (05:00)". */
export function className(name) {
  const [job, hour] = name.split("@");
  return hour ? `${job} (${hour}:00)` : job;
}

/** How often L minutes come round: "every 10 min", "every 6 h", "every day", "every week". */
export function describeEvery(L) {
  if (L === 10080) return "every week";
  if (L % 1440 === 0) return L === 1440 ? "every day" : `every ${L / 1440} days`;
  if (L % 60 === 0) return L === 60 ? "every hour" : `every ${L / 60} h`;
  return `every ${L} min`;
}

/** Everything the panel shows for one job, from /api/schedule. */
export function explain(jobName, schedule) {
  const job = schedule.jobs.find((j) => j.job === jobName);
  if (!job) return null;
  const cls = new Map(schedule.jobs.flatMap((j) => j.classes.map((c) => [c.name, { ...c, job: j.job }])));
  const pairs = [];
  for (const p of schedule.pairs) {
    const uMine = cls.get(p.u).job === jobName;
    const vMine = cls.get(p.v).job === jobName;
    if (uMine === vMine) continue;            // neither, or two classes of this job
    const [self, other, gap] = uMine ? [p.u, p.v, p.diff] : [p.v, p.u, -p.diff];
    pairs.push({ self, other, otherJob: cls.get(other).job, p: cls.get(self).p, q: cls.get(other).p,
                 gcd: p.gcd, gap, meets: p.meets, every: p.every ?? null, nextUs: p.next_us ?? null });
  }
  pairs.sort((x, y) => (y.meets - x.meets) || ((x.nextUs ?? Infinity) - (y.nextUs ?? Infinity))
                       || x.other.localeCompare(y.other));
  return { job: job.job, cron: job.cron, heavy: job.heavy, classes: job.classes, pairs };
}

function node(tag, text = "", cls = "") {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text) n.textContent = text;
  return n;
}

/** Fill the panel with the explanation of one job. */
export function renderExplain(panel, info) {
  panel.replaceChildren();
  if (!info) return;
  const title = node("h3", info.job);
  if (info.heavy) title.append(" ", node("span", "heavy job", "heavy"));
  const cron = node("p", "Cron: ");
  cron.append(node("code", info.cron));
  const congruences = node("ul", "", "congruences");
  for (const c of info.classes) {
    const li = node("li");
    li.append(node("code", `t ≡ ${c.a} (mod ${c.p})`), ` ${c.every}, ${c.at}`);
    congruences.append(li);
  }
  const unit = node("p", "t counts minutes since Monday 12 October 2026, 00:00 in Baku.", "note");

  const meets = info.pairs.filter((p) => p.meets);
  const never = info.pairs.filter((p) => !p.meets);
  const list = (pairs, verb) => {
    const ul = node("ul", "", "pairs");
    for (const p of pairs) {
      const li = node("li");
      li.append(node("strong", className(p.other)), " ",
                node("code", `gcd(${p.p}, ${p.q}) = ${p.gcd}`), ` ${verb} the gap ${p.gap}`);
      if (p.meets) li.append(`: next ${formatHM(p.nextUs / 1000)}, then ${describeEvery(p.every)}`);
      ul.append(li);
    }
    return ul;
  };
  const rest = node("details", "", "never");                // long on a phone: folded away
  rest.append(node("summary", `Never meets ${never.length} other run classes`), list(never, "does not divide"));
  panel.append(title, cron, congruences, unit,
               node("h4", `Meets ${meets.length} other run classes`), list(meets, "divides"), rest);
}
