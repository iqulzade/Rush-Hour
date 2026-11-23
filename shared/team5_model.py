"""Team 5 - Rush Hour on the Server - the model (team5_model.py).

Solves our model step by step: run classes, the meeting graph (Q1), its maximal cliques
with their meeting classes by the general Chinese remainder theorem (Q2), overlaps of
the heavy jobs by rule (1) (Q3) and the rescheduling problem (Q4), and checks every
result by brute force. Needs no data; team5_log.py compares it with the server log.

Time t counts minutes from Monday 12 Oct 2026 00:00, Baku time (UTC+4, no DST).
Usage: python3 team5_model.py                (standard library only, Python 3.9+)
"""
from collections import Counter, namedtuple
from datetime import datetime, timedelta
from itertools import combinations
from math import gcd

EPOCH = datetime(2026, 10, 12)          # t = 0
T0 = 8211                               # Sat 17 Oct 16:51, start of the data window
DAY, WEEK = 1440, 10080
MON, SUN = 0, 6
SLACK = 30                              # (A7): sync at most 30 min after the backup


def every(step, first=0):
    """Start minutes in one week of a job that runs every `step` minutes."""
    return list(range(first, WEEK, step))


def at(*times, days=range(7)):
    """Start minutes in one week of a job that runs at the clock times on `days`."""
    return sorted(d * DAY + int(x[:2]) * 60 + int(x[3:]) for d in days for x in times)


JOBS = {   # one week of start minutes; the cron line or timer is in the comment
    "health-check": every(5),                                 # */5 * * * *
    "sysstat-collect": every(10),                             # timer *:00/10
    "cron-hourly": every(60, 17),                             # 17 * * * *
    "offsite-sync": at("02:00", "08:00", "14:00", "20:00"),   # 0 2,8,14,20 * * *
    "shift-report": at("00:00", "08:00", "16:00"),            # 0 */8 * * *
    "cert-renew": at("00:43", "12:43"),                       # 43 0,12 * * *
    "db-backup": at("02:00"),                                 # 0 2 * * *
    "dpkg-db-backup": at("00:00"),                            # timer 00:00
    "sysstat-rotate": at("00:00"),                            # timer 00:00
    "sysstat-summary": at("00:07"),                           # timer 00:07
    "e2scrub-reap": at("03:10"),                              # 10 3 * * *
    "cron-daily": at("06:25"),                                # 25 6 * * *
    "five-hour-test": at("00:00", "05:00", "10:00", "15:00", "20:00"),  # 0 */5 * * *
    "weekly-report": at("08:00", days=[MON]),                 # 0 8 * * 1
    "db-maintenance": at("02:00", days=[SUN]),                # 0 2 * * 0
    "e2scrub-weekly": at("03:30", days=[SUN]),                # 30 3 * * 0
    "cron-weekly": at("06:47", days=[SUN]),                   # 47 6 * * 7
}
NEW_TIMES = {   # the Q4 schedule for d = 30, installed on 13 Nov 2026
    "offsite-sync": at("02:30", "08:30", "14:30", "20:30"),   # 30 2,8,14,20 * * *
    "db-maintenance": at("01:30", days=[SUN]),                # 30 1 * * 0
}
SWITCH = "2026-11-13 00:19"             # first minute of the new schedule
HEAVY = ("db-backup", "offsite-sync", "db-maintenance")

Cls = namedtuple("Cls", "name job p a")     # run class: t = a (mod p)


def run_classes(job, W):
    """Run classes of a job with start minutes W in one week (predicate P(j))."""
    gaps = {b - a for a, b in zip(W, W[1:] + [W[0] + WEEK])}
    if len(gaps) == 1:                              # P(j) true: one congruence
        return [Cls(job, job, WEEK // len(W), W[0])]
    times = sorted({w % DAY for w in W})            # P(j) false: one class per time,
    assert len(W) == 7 * len(times)                 # which needs the same times daily
    return [Cls(f"{job}@{a // 60:02d}", job, DAY, a) for a in times]


def classes(jobs):
    return [c for job, W in jobs.items() for c in run_classes(job, W)]


def minute(s):
    """'2026-11-13 00:19[:xx]' -> minute t (seconds are dropped)."""
    x = datetime.strptime(s[:16], "%Y-%m-%d %H:%M") - EPOCH
    return int(x.total_seconds()) // 60


V, V_NEW = classes(JOBS), classes({**JOBS, **NEW_TIMES})
T_NEW = minute(SWITCH)
B, O, M = (next(c for c in V if c.job == j) for j in HEAVY)
O_NEW, M_NEW = (next(c for c in V_NEW if c.job == j) for j in HEAVY[1:])


def when(t):
    """Minute t as a date and time, e.g. 'Sun 18 Oct 02:00'."""
    x = EPOCH + timedelta(minutes=t)
    return f"{x:%a} {x.day} {x:%b %H:%M}"


def clock(c, a=None):
    """Offset a of class c as a time of day, with the weekday for weekly classes."""
    x = EPOCH + timedelta(minutes=c.a if a is None else a)
    return f"{x:%a %H:%M}" if c.p == WEEK else f"{x:%H:%M}"


def describe(L):
    if L in (DAY, WEEK):
        return {DAY: "daily", WEEK: "weekly"}[L]
    return f"every {L // 60} h" if L % 60 == 0 else f"every {L} min"


# ---- Number theory: meetings and the general Chinese remainder theorem -------------

def meets(u, v):
    """u ~ v: some minute is a start of both, iff gcd(p_u, p_v) | (a_u - a_v)."""
    return (u.a - v.a) % gcd(u.p, v.p) == 0


def inverse(x, m):
    """x^-1 (mod m) by the extended Euclidean algorithm; needs gcd(x, m) = 1."""
    r0, r1, s0, s1 = m, x % m, 0, 1
    while r1:
        q = r0 // r1
        r0, r1, s0, s1 = r1, r0 - q * r1, s1, s0 - q * s1
    assert r0 == 1
    return s0 % m


def crt(U):
    """Common starts of the classes in U as one class (r, L), or None if they never meet.

    Merges the congruences one at a time. From t = r (mod L) and t = a (mod p) with
    g = gcd(L, p): t = r + Lk with Lk = a - r (mod p), so g | (a - r) and
    k = ((a - r) / g) * (L / g)^-1 (mod p / g); the result is unique mod lcm(L, p).
    """
    r, L = 0, 1
    for c in U:
        g = gcd(L, c.p)
        if (c.a - r) % g:
            return None
        k = (c.a - r) // g * inverse(L // g, c.p // g) % (c.p // g)
        r, L = r + L * k, L * c.p // g
    return r % L, L


def first_meeting(r, L, t0):
    """f(U): the first minute t >= t0 with t = r (mod L)."""
    return t0 + (r - t0) % L


# ---- Meeting graph (Q1) and maximal cliques (Q2) ----------------------------------

def edges(cl):
    return {frozenset((u.name, v.name)) for u, v in combinations(cl, 2) if meets(u, v)}


def bron_kerbosch(R, P, X, nbr, out):
    """Bron-Kerbosch with pivoting: adds every maximal clique that contains R to out."""
    if not P and not X:
        out.append(R)
        return
    pivot = max(sorted(P | X), key=lambda w: len(P & nbr[w]))
    for v in sorted(P - nbr[pivot]):
        bron_kerbosch(R | {v}, P & nbr[v], X & nbr[v], nbr, out)
        P = P - {v}
        X = X | {v}


def groups(cl, E, t0):
    """All maximal cliques, and the groups (size >= 2) as (f, r, L, classes)."""
    nbr = {c.name: set() for c in cl}
    for u, v in map(tuple, E):
        nbr[u].add(v)
        nbr[v].add(u)
    found = []
    bron_kerbosch(set(), set(nbr), set(), nbr, found)
    by = {c.name: c for c in cl}
    out = []
    for U in found:
        if len(U) > 1:
            U = sorted((by[n] for n in U), key=cl.index)
            r, L = crt(U)
            out.append((first_meeting(r, L, t0), r, L, U))
    return found, sorted(out)


# ---- Heavy jobs: rule (1), (C2) and the rescheduling search (Q4) -------------------

def gap(u, v):
    """g_uv = gcd(p_u, p_v) and r_uv = (a_v - a_u) mod g_uv."""
    g = gcd(u.p, v.p)
    return g, (v.a - u.a) % g


def apart(u, v, du, dv):
    """Rule (1): runs of du and dv minutes never overlap iff du <= r_uv <= g_uv - dv."""
    g, r = gap(u, v)
    assert du <= g and dv <= g
    return du <= r <= g - dv


def c2(b, o, dB):
    """(C2): the next sync starts dB to dB + SLACK minutes after each backup starts."""
    return dB <= (o.a - b.a) % gcd(b.p, o.p) <= dB + SLACK


def shift(u, a):
    """Signed move of class u to offset a, the shorter way round (sigma = |shift|)."""
    s = (a - u.a) % u.p
    return s - u.p if s > u.p // 2 else s


NEAREST = {u: sorted(range(u.p), key=lambda a: (abs(shift(u, a)), a)) for u in (B, O, M)}


def best_schedules(dB, dO, dM, move_backup=False):
    """Q4: the smallest total shift and every schedule (aB, aO, aM) that reaches it.

    Bounded exhaustive search: the offsets of each job are tried nearest first, and a
    branch stops once its shift alone is larger than the best total found so far, so
    every schedule that could tie or win is tested. db-backup stays fixed (A8) unless
    move_backup is set.
    """
    best, found = float("inf"), []
    for aB in NEAREST[B] if move_backup else [B.a]:
        sB, b = abs(shift(B, aB)), B._replace(a=aB)
        if sB > best:
            break
        for aO in NEAREST[O]:
            sO, o = abs(shift(O, aO)), O._replace(a=aO)
            if sB + sO > best:
                break
            if not (c2(b, o, dB) and apart(b, o, dB, dO)):
                continue
            for aM in NEAREST[M]:
                cost, m = sB + sO + abs(shift(M, aM)), M._replace(a=aM)
                if cost > best:
                    break
                if apart(b, m, dB, dM) and apart(o, m, dO, dM):
                    if cost < best:
                        best, found = cost, []
                    found.append((aB, aO, aM))
    return best, found


def limits(b, o, m):
    """Longest safe run of each heavy job. Each inequality of rule (1) bounds only one
    run time (d_u <= r_uv and d_v <= g_uv - r_uv), so the safe run times form a box."""
    lim = {b.job: DAY, o.job: DAY, m.job: DAY}
    for u, v in ((b, o), (b, m), (o, m)):
        g, r = gap(u, v)
        lim[u.job] = min(lim[u.job], r)
        lim[v.job] = min(lim[v.job], g - r)
    return lim


# ---- Brute force: expand the classes into start minutes (no number theory) ---------

def starts(c, lo, hi):
    return range(lo + (c.a - lo) % c.p, hi, c.p)


def busy(c, d):
    """Busy minutes of one week (mod WEEK) for runs of d minutes; periods divide WEEK."""
    return {(t + k) % WEEK for t in starts(c, 0, WEEK) for k in range(d)}


def crowds(cl):
    """For each minute of one week, the set of classes that start in it."""
    at_t = {}
    for c in cl:
        for t in starts(c, 0, WEEK):
            at_t.setdefault(t, set()).add(c.name)
    return at_t


# ---- Printing ----------------------------------------------------------------------

def show(text, indent=4, width=92):
    """Print text wrapped at `width` characters."""
    words, line = text.lstrip(" ").split(" "), " " * (len(text) - len(text.lstrip(" ")))
    for i, word in enumerate(words):
        if i and len(line) + 1 + len(word) > width:
            print(line)
            line = " " * indent + word
        else:
            line += (" " if i else "") + word
    print(line)


def pair_names(b, o, m):
    return (("BO", b, o), ("BM", b, m), ("OM", o, m))


def show_model(cl, t0, title):
    E = edges(cl)
    found, grp = groups(cl, E, t0)
    show(f"== {title}: |E| = {len(E)}; {len(found)} maximal cliques = "
         f"{len(found) - len(grp)} isolated jobs + {len(grp)} groups")
    show("  isolated: " + ", ".join(n for U in found if len(U) == 1 for n in U))
    for f, r, L, U in grp:
        show(f"  r = {r:4} (mod {L:5}), first {when(f)}, {describe(L)}: "
             + ", ".join(c.name for c in U), indent=8)
        part = [c for c in U if c.p < WEEK]
        if L == WEEK and len(part) > 2:                 # the daily part of the group
            r2, L2 = crt(part)
            show(f"      without its weekly job: r = {r2} (mod {L2}), {describe(L2)}",
                 indent=8)
    count = Counter(len(s) for s in crowds(cl).values())
    show(f"  minutes per week with k starts: {dict(sorted(count.items()))}; "
         f"{sum(n for k, n in count.items() if k >= 3)} minutes with 3 or more")
    return E, grp


def show_q3(b, o, m, title):
    parts = []
    for name, u, v in pair_names(b, o, m):
        g, r = gap(u, v)
        parts.append(f"r_{name} = {r} (g = {g})")
    show(f"  {title}: " + ", ".join(parts))


def show_q4():
    show("== Q4: B = db-backup, O = offsite-sync, M = db-maintenance; B stays at 02:00")
    for d in (15, 30, 60):
        best, sols = best_schedules(d, d, d)
        (_, aO, aM), = sols
        show(f"  d = {d}: O {clock(O, aO)} ({shift(O, aO):+}), M {clock(M, aM)} "
             f"({shift(M, aM):+}), total {best}, unique")
    ok = all(best_schedules(d, d, d) == (2 * d, [(B.a, B.a + d, M.a - d)])
             for d in range(1, 121))
    show(f"  every d = 1..120: unique optimum O +d, M -d, total 2d: {ok}")
    best, sols = best_schedules(121, 121, 121)
    (_, aO, aM), = sols
    show(f"  d = 121: O {clock(O, aO)} ({shift(O, aO):+}), M {clock(M, aM)} "
         f"({shift(M, aM):+}), total {best}, unique")
    for d in (15, 30, 60):
        best, sols = best_schedules(d, d, d, move_backup=True)
        show(f"  B may move too, d = {d}: total {best}, {len(sols)} optima: " + "; ".join(
            f"B {clock(B, aB)}, O {clock(O, aO)}, M {clock(M, aM)}"
            for aB, aO, aM in sols))


def show_new():
    """The new schedule: its groups, and how long each heavy run may take."""
    E, E_new = edges(V), edges(V_NEW)
    _, grp_new = show_model(V_NEW, T_NEW, f"New schedule from {when(T_NEW)}")
    show("  edges removed: " + ", ".join(sorted(" ~ ".join(sorted(e)) for e in E - E_new))
         + f"; edges added: {len(E_new - E)}")
    heavy2 = [U for _, _, _, U in grp_new if sum(c.job in HEAVY for c in U) > 1]
    show(f"  groups with two or more heavy jobs: {len(heavy2)}")
    show_q3(B, O_NEW, M_NEW, "new schedule")
    show("  safe while each run stays within " + ", ".join(
        f"{j} {v} min" for j, v in limits(B, O_NEW, M_NEW).items()))


# ---- Checks: the same questions answered by brute force ----------------------------

def check_graphs():
    """Q1 and Q2 for both schedules against the expanded start minutes."""
    for cl, t0 in ((V, T0), (V_NEW, T_NEW)):
        E = edges(cl)
        found, grp = groups(cl, E, t0)
        S = {c.name: set(starts(c, 0, WEEK)) for c in cl}
        for u, v in combinations(cl, 2):                       # Q1: all pairs
            assert bool(S[u.name] & S[v.name]) == (frozenset((u.name, v.name)) in E)
        together = {frozenset(s) for s in crowds(cl).values() if len(s) > 1}
        tops = {s for s in together if not any(s < x for x in together)}
        assert tops == {frozenset(c.name for c in U) for _, _, _, U in grp}
        lone = {c.name for c in cl} - set().union(*together)
        assert lone == {n for U in found if len(U) == 1 for n in U}
        for f, r, L, U in grp:                                 # Q2: every meeting
            common = set.intersection(*(set(starts(c, t0, t0 + 2 * WEEK)) for c in U))
            assert common == set(range(f, t0 + 2 * WEEK, L))
    for _, u, v in pair_names(B, O, M):                        # Q3: old schedule
        assert busy(u, 1) & busy(v, 1)


def check_rule1(settings):
    """Rule (1) against the busy minutes in every distinct case; returns the count."""
    cases = 0
    for dB, dO, dM in settings:
        tests = [(B, O._replace(a=k), dB, dO) for k in range(360)]
        tests += [(B, M._replace(a=(B.a + k) % WEEK), dB, dM) for k in range(DAY)]
        tests += [(O._replace(a=0), M._replace(a=k), dO, dM) for k in range(360)]
        for u, v, du, dv in tests:
            assert apart(u, v, du, dv) == (not busy(u, du) & busy(v, dv))
            cases += 1
    return cases


def check_q4(settings):
    """Q4 without rule (1): each optimum is free of overlaps, and every other schedule
    that satisfies (C2) at no higher cost overlaps. Returns the number of those rivals."""
    rivals = 0
    for dB, dO, dM in settings:
        best, sols = best_schedules(dB, dO, dM)
        RB = busy(B, dB)
        for aO in range(O.p):
            o = O._replace(a=aO)
            first = min((t - B.a) % DAY for t in starts(o, 0, DAY))   # (C2) by brute
            if not dB <= first <= dB + SLACK:
                continue
            RO, left = busy(o, dO), best - abs(shift(O, aO))
            for s in range(-left, left + 1):
                m = M._replace(a=(M.a + s) % WEEK)
                free = not (RB & RO or RB & busy(m, dM) or RO & busy(m, dM))
                assert free == ((B.a, aO, m.a) in sols)
                rivals += not free
    return rivals


def main():
    show(f"== Run classes, old schedule: {len(JOBS)} jobs -> {len(V)} classes, "
         f"written as name (a), by period p")
    for p in sorted({c.p for c in V}):
        show(f"  p = {p:5}: " + ", ".join(f"{c.name} ({c.a})" for c in V if c.p == p),
             indent=14)
    show_model(V, T0, "Q1, Q2, old schedule")
    show_q3(B, O, M, "Q3, old schedule")
    show_q4()
    show_new()
    show("== Checks (brute force, no number theory)")
    check_graphs()
    show("  Q1, Q2: for both schedules, all 210 pairs, the groups, the isolated jobs and "
         "every meeting in two weeks agree with the expanded start minutes; Q3: every "
         "heavy pair shares start minutes under the old schedule")
    settings = [(d, d, d) for d in (15, 30, 60)]
    show(f"  rule (1) agrees with the busy minutes in all {check_rule1(settings):,} cases "
         f"(2,160 for each of d = 15, 30 and 60)")
    show(f"  Q4: each optimum is free of overlaps, and all {check_q4(settings):,} other "
         f"schedules that satisfy (C2) at no higher cost overlap (d = 15, 30 and 60)")


if __name__ == "__main__":
    main()
