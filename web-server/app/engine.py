"""Game rules: states, the counted window, real counts, late stamps and scores.

The pure functions at the top are the rules. `Game` applies them to the database with
server time; it is the only place where the game's state changes. Real counts use the
plain journal stamps: a start counts in the second its stamp falls in and is never moved
(root CLAUDE.md, counting rule). Only web-server/nats/check_starts.py treats a late C
stamp differently, and only to check the timers.
"""

import asyncio
import hmac
import json
import logging
import sqlite3
import sys
import time
from pathlib import Path

from . import security

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "shared"))
from game_model import q1 as model_q1, q2_expected as model_q2  # noqa: E402

US = 1_000_000
GUESS_US = 30 * US                           # Guessing lasts 30 s after Stop (the phone's rules
                                             # and Running note say "30 s": static/index.html)
WARN_US = 6 * US                             # no final counts by Stop + 1 s + 5 s: warn (A and B
                                             # leave gaps of up to 4 s; the heartbeat adds up to 1 s)
LATE_US = 900_000                            # the admin page warns about a start later than this
CLOCK_MAX_AGE_S = 130                        # Start needs an offset measured this recently
WATERMARK_MAX_AGE_S = 10                     # ... and a watermark at most this old (normally under 6 s)
SCHEDULES = {"a": (2, 4), "b": (0, 6)}       # (r, m): game-a.timer *:*:02/4, game-b.timer *:*:00/6
TOPS = {1: 1000, 2: 2000}                    # the most points for question 1 and 2
ENDED = frozenset({"revealed", "discarded"})  # New game is possible from these

log = logging.getLogger("rush.engine")


def now_us():
    return time.time_ns() // 1000


class GameError(Exception):
    """A refused action, with the HTTP status and a short reason."""

    def __init__(self, status, reason):
        super().__init__(reason)
        self.status, self.reason = status, reason


# ---- The rules ----------------------------------------------------------------------

def window(start_us, stop_us):
    """[S, E): from the first full second after Start up to, but not including, the
    second in which Stop was pressed."""
    S = start_us // US + 1
    return S, max(S, stop_us // US)


def real_counts(starts, S, E):
    """(Q1, Q2) from the journal stamps of the game-job starts, given as (job, ts_us).

    Q1: seconds of [S, E) that hold both an A and a B start.
    Q2: C starts stamped in a second of [S, E) that also holds an A or B start.
    """
    a, b, c = set(), set(), []
    for job, ts in starts:
        s = ts // US
        if S <= s < E:
            if job == "a":
                a.add(s)
            elif job == "b":
                b.add(s)
            elif job == "c":
                c.append(s)
    return len(a & b), sum(1 for s in c if s in a or s in b)


def late_stamps(starts, S, E):
    """A or B starts stamped in [S, E) but outside their scheduled second, and the
    scheduled seconds of [S, E) with no start: what explains Q1's model and log differing."""
    late, stamped = [], {job: set() for job in SCHEDULES}
    for job, ts in starts:
        s = ts // US
        if job not in SCHEDULES or not S <= s < E:
            continue
        stamped[job].add(s)
        r, m = SCHEDULES[job]
        due = s - (s - r) % m
        if due != s:
            late.append({"job": job, "due_s": due, "ts_us": ts, "delay_us": ts - due * US})
    missing = [{"job": job, "due_s": s} for s in range(S, E) for job, (r, m) in SCHEDULES.items()
               if s % m == r and s not in stamped[job]]
    return sorted(late, key=lambda x: x["ts_us"]), missing


def slow_starts(starts, S, E, read_to_us):
    """The A and B starts of the window [S, E) more than 900 ms late, for the admin page's
    warning. It changes no count.

    starts: (job, ts_us) stamped in [S, E + 6) s; read_to_us: the watermark. A start is of
    the window if its due second or its stamp lies in it. A due second that holds no start
    is listed, with no stamp, once the journal is read more than 900 ms past it. C has no
    due second, because its delay is random, so it cannot be late.
    """
    late, started = [], set()
    for job, ts in starts:
        if job not in SCHEDULES:
            continue
        r, m = SCHEDULES[job]
        s = ts // US
        due = s - (s - r) % m
        started.add((job, due))
        delay = ts - due * US
        if delay > LATE_US and (S <= due < E or S <= s < E):
            late.append({"job": job, "due_s": due, "ts_us": ts, "delay_us": delay})
    late += [{"job": job, "due_s": due, "ts_us": None, "delay_us": None}
             for due in range(S, E) for job, (r, m) in SCHEDULES.items()
             if due % m == r and (job, due) not in started and read_to_us > due * US + LATE_US]
    return sorted(late, key=lambda x: (x["due_s"], x["job"]))


def late_text(late):
    """The admin page's warning about slow_starts(), or None. It names no job and no time,
    because the admin screen may be projected during a game."""
    if not late:
        return None
    one = len(late) == 1
    return (f"{len(late)} A or B {'start' if one else 'starts'} of this game {'was' if one else 'were'} "
            f"more than {LATE_US // 1000} ms late (at 1000 ms a start counts in the wrong second)")


def score(answer, actual, top):
    """The most points minus 10% of them per unit off, never below 0; no answer scores 0."""
    if answer is None:
        return 0
    return max(0, top - top // 10 * abs(answer - actual))


def leaderboard(players, answers, q1, q2):
    """Every player's answers and scores, best first.

    players: (player_id, nickname, joined_us); answers: (player_id, question, value,
    received_us). Ties go to the player whose last answer reached the server first.
    """
    given = {pid: {} for pid, _, _ in players}
    for pid, question, value, received in answers:
        given[pid][question] = (value, received)
    rows = []
    for pid, nickname, joined in players:
        mine = given[pid]
        a1, a2 = (mine.get(q, (None, None))[0] for q in (1, 2))
        s1, s2 = score(a1, q1, TOPS[1]), score(a2, q2, TOPS[2])
        finished = max((t for _, t in mine.values()), default=None)
        rows.append({"player_id": pid, "nickname": nickname, "answer1": a1, "answer2": a2,
                     "score1": s1, "score2": s2, "total": s1 + s2, "finished_us": finished,
                     "joined_us": joined})
    rows.sort(key=lambda r: (-r["total"], float("inf") if r["finished_us"] is None
                             else r["finished_us"], r["joined_us"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return rows


# ---- The game -------------------------------------------------------------------------

class Game:
    """The current game. Only the admin moves its state, except the deadline."""

    def __init__(self, db, hub, settings, clock=now_us, guess_us=GUESS_US):
        self.db, self.hub, self.settings, self.now_us = db, hub, settings, clock
        self.guess_us = guess_us
        self.watermark_us = None       # job-agent's heartbeat: the newest A, B or C stamp it sent
        self.offset = None             # (offset_s or None, measured_us) from clock.py
        self._deadline = None          # asyncio TimerHandle for the deadline, guess_us after Stop
        self.row = db.current_game()
        if self.row is None:
            db.new_game(security.GAME_PIN, self.now_us(), "startup")
            self.row = db.current_game()

    @property
    def state(self):
        return self.row["state"]

    @property
    def game_id(self):
        return self.row["id"]

    def _move(self, state, by, now, **fields):
        self.db.move(self.game_id, state, now, by, **fields)
        self.row = self.db.current_game()
        self.hub.publish(("live", "game"), self.public_state())
        log.info("game %s: %s (%s)", self.game_id, state, by)

    def _require(self, state, action):
        if self.state != state:
            raise GameError(409, f"{action} is possible only in {state.title()}; "
                                 f"the game is {self.state.title()}")

    # ---- inputs from job-agent and clock.py ----

    def set_watermark(self, watermark_us):
        if self.watermark_us is None or watermark_us > self.watermark_us:
            self.watermark_us = watermark_us

    def set_offset(self, offset_s, measured_us):
        self.offset = (offset_s, measured_us)

    def clock_status(self):
        """(ok, offset_ms or None, age_s or None) of the latest NTP measurement."""
        if self.offset is None:
            return False, None, None
        offset_s, measured = self.offset
        age = (self.now_us() - measured) / US
        if offset_s is None:
            return False, None, age
        offset_ms = offset_s * 1000
        return abs(offset_ms) < self.settings.offset_limit_ms and age <= CLOCK_MAX_AGE_S, offset_ms, age

    def start_refused(self):
        """Why Start would be refused in Lobby now, or None: the clock, or a watermark over
        10 s old. A job-agent that stalled would otherwise show only after the class has
        played."""
        reasons = []
        ok, offset_ms, age_s = self.clock_status()
        if not ok:
            shown = "unknown" if offset_ms is None else f"{offset_ms:+.3f} ms, measured {age_s:.0f} s ago"
            reasons.append(f"Start needs the clock offset to 10.13.2.4 measured in the last {CLOCK_MAX_AGE_S} s "
                           f"and under {self.settings.offset_limit_ms} ms; it is {shown}")
        if self.watermark_us is None:
            shown = "there is no heartbeat from job-agent yet"
        else:
            age_us = self.now_us() - self.watermark_us
            shown = f"it is {age_us / US:.1f} s old" if age_us > WATERMARK_MAX_AGE_S * US else None
        if shown:
            reasons.append(f"Start needs job-agent's watermark at most {WATERMARK_MAX_AGE_S} s old; {shown}")
        return ". ".join(reasons) or None

    # ---- state moves ----

    def startup(self):
        """After a (re)start: a game whose deadline passed is Locked; otherwise the
        deadline is armed again."""
        if self.state == "guessing":
            if self.now_us() >= self.row["deadline_us"]:
                self._move("locked", "restart", self.now_us(), locked_us=self.now_us())
            else:
                self._arm_deadline()

    def new_game(self):
        if self.state not in ENDED:
            raise GameError(409, f"New game is possible only after Reveal or Discard; "
                                 f"the game is {self.state.title()}")
        now = self.now_us()
        self.db.new_game(security.GAME_PIN, now, "admin")          # the same PIN every game
        self.row = self.db.current_game()
        self.hub.publish(("live", "game"), self.public_state())
        log.info("game %s: lobby (admin)", self.game_id)

    def start(self):
        self._require("lobby", "Start")
        refused = self.start_refused()
        if refused:
            raise GameError(409, refused)
        now = self.now_us()
        self._move("running", "admin", now, start_us=now)

    def stop(self):
        self._require("running", "Stop")
        now = self.now_us()
        self._move("guessing", "admin", now, stop_us=now, deadline_us=now + self.guess_us)
        self._arm_deadline()

    def discard(self):
        """End a game without results, for example when job-agent is down after Stop and
        Reveal can never come. It is logged like every move; New game is possible next."""
        if self.state in ENDED:
            raise GameError(409, f"Discard is possible only before Reveal; the game is {self.state.title()}")
        self.close()
        self._move("discarded", "admin", self.now_us())

    def close(self):
        """Cancel the deadline timer (at shutdown, or when the game is discarded)."""
        if self._deadline is not None:
            self._deadline.cancel()
            self._deadline = None

    def _arm_deadline(self):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return                      # no event loop (pure tests): lock_if_due() is called directly
        if self._deadline is not None:
            self._deadline.cancel()
        delay = max(0.0, (self.row["deadline_us"] - self.now_us()) / US)
        self._deadline = loop.call_later(delay, self.lock_if_due)

    def lock_if_due(self):
        if self.state != "guessing":
            return
        now = self.now_us()
        if now < self.row["deadline_us"]:
            self._arm_deadline()        # woken a little early: wait for the rest
            return
        self._move("locked", "deadline", now, locked_us=now)

    def counts_final(self):
        """True once job-agent has sent a game start stamped at Stop + 1 s or later: every
        start before it is then stored. A reader that stalls never gets there."""
        stop = self.row["stop_us"]
        return stop is not None and self.watermark_us is not None and self.watermark_us >= stop + US

    def counts_warning(self):
        if self.state not in ("guessing", "locked") or self.counts_final():
            return None
        if self.now_us() < self.row["stop_us"] + WARN_US:
            return None
        if self.watermark_us is None:
            return "counts not final: no heartbeat from job-agent yet"
        # No number: the watermark is the stamp of an A, B or C start, still secret here.
        return "counts not final: job-agent has sent no game start stamped Stop + 1 s or later"

    def late_starts(self):
        """The A and B starts of this game's window (so far, while Running) that were more
        than 900 ms late."""
        start, stop = self.row["start_us"], self.row["stop_us"]
        if self.state == "running":
            stop = self.now_us()
        if start is None or stop is None:
            return []                   # Lobby, or discarded before Stop: no window
        S, E = window(start, stop)
        return slow_starts(self.db.game_starts(S * US, (E + 6) * US), S, E, self.watermark_us or 0)

    def reveal(self):
        self._require("locked", "Reveal")
        if not self.counts_final():
            raise GameError(409, self.counts_warning() or "counts are not final yet")
        now = self.now_us()
        results = self._results()
        self._move("revealed", "admin", now, revealed_us=now, results=json.dumps(results))

    def _results(self):
        S, E = window(self.row["start_us"], self.row["stop_us"])
        starts = self.db.game_starts(S * US, E * US)
        q1_log, q2_log = real_counts(starts, S, E)
        late, missing = late_stamps(starts, S, E)
        q1_model, q2_exp = model_q1(S, E), model_q2(S, E)
        a = {ts // US for job, ts in starts if job == "a"}
        b = {ts // US for job, ts in starts if job == "b"}
        answers = self.db.answers(self.game_id)
        return {
            "game_id": self.game_id,
            "window": {"S": S, "E": E, "seconds": E - S,
                       "start_us": self.row["start_us"], "stop_us": self.row["stop_us"]},
            "q1": {"model": q1_model, "log": q1_log, "differs": q1_model != q1_log},
            "q2": {"expected": float(q2_exp), "expected_fraction": [q2_exp.numerator, q2_exp.denominator],
                   "log": q2_log},
            "late_stamps": late,
            "missing": missing,
            "timeline": {job: [ts for j, ts in starts if j == job] for job in ("a", "b", "c")},
            "meetings": sorted(a & b),
            "c_hits": [ts for job, ts in starts if job == "c" and (ts // US in a or ts // US in b)],
            "guesses": {str(q): sorted(v for _, qq, v, _ in answers if qq == q) for q in (1, 2)},
            "leaderboard": leaderboard(self.db.players(self.game_id), answers, q1_log, q2_log),
        }

    # ---- players ----

    def join(self, pin, nickname):
        """(player_id, nickname) of a new player; joining is open in Lobby and Running."""
        if self.state not in ("lobby", "running"):
            raise GameError(409, "joining is closed: the game has stopped")
        if not hmac.compare_digest(str(pin).encode("utf-8", "replace"), self.row["pin"].encode()):
            raise GameError(403, "wrong PIN")
        try:
            nickname, key = security.clean_nickname(nickname)
        except ValueError as err:
            raise GameError(422, str(err)) from None
        pid = security.new_player_id()
        try:
            self.db.add_player(pid, self.game_id, nickname, key, self.now_us())
        except sqlite3.IntegrityError:
            raise GameError(409, "that nickname is taken in this game") from None
        self.hub.publish("game", {"type": "players", "count": self.db.player_count(self.game_id)})
        return pid, nickname

    def answer(self, player_id, question, value):
        """Store one answer; returns the server time it was received."""
        now = self.now_us()
        player = self.db.player(player_id) if player_id else None
        if player is None or player["game_id"] != self.game_id:
            raise GameError(401, "join this game first")
        if question not in (1, 2) or type(value) is not int or not 0 <= value <= 9999:
            raise GameError(422, "an answer is a whole number from 0 to 9999 for question 1 or 2")
        if self.state != "guessing" or now >= self.row["deadline_us"]:
            raise GameError(409, "answers are taken only while guessing, before the deadline")
        try:
            self.db.add_answer(player_id, question, value, now)
        except sqlite3.IntegrityError:
            raise GameError(409, f"question {question} is already answered") from None
        return now

    # ---- views (the secrecy filter in security.py decides what leaves the server) ----

    def public_state(self):
        r = self.row
        out = {"type": "state", "state": r["state"], "game_id": r["id"],
               "players": self.db.player_count(r["id"]),
               "joining": r["state"] in ("lobby", "running"),
               "start_us": r["start_us"], "stop_us": r["stop_us"]}
        if r["stop_us"] is not None:            # the counted seconds, by the one rule (window)
            S, E = window(r["start_us"], r["stop_us"])
            out["window"] = {"S": S, "E": E, "seconds": E - S}
        if r["state"] == "guessing":
            out["deadline_us"] = r["deadline_us"]
        return out

    def me(self, player_id):
        player = self.db.player(player_id) if player_id else None
        if player is None:
            raise GameError(401, "join a game first")
        answers = self.db.player_answers(player_id)
        out = {"type": "me", "joined": True, "nickname": player["nickname"], "game_id": player["game_id"],
               "current": player["game_id"] == self.game_id,
               "answers": {str(q): v for q, (v, _) in sorted(answers.items())}}
        if out["current"] and self.state == "revealed":
            board = json.loads(self.row["results"])["leaderboard"]
            row = next((r for r in board if r["player_id"] == player_id), None)
            if row is not None:
                out["score"] = {k: row[k] for k in ("rank", "score1", "score2", "total")}
        return out

    def results(self):
        """The Reveal results: counts, model, late stamps, timeline, guesses, and every player:
        rank, answers, points, and `answered_s`, the seconds from Stop to their last answer (None
        without one; it breaks ties). It is cut to the millisecond, not rounded (1.234567 s is
        1.234), as the phone's own line after the press (secondsAfter in static/js/clock.js)."""
        if self.state == "discarded":
            raise GameError(404, "no results: the game was discarded")
        if self.state != "revealed":
            raise GameError(404, "no results until Reveal")
        r = json.loads(self.row["results"])
        stop = r["window"]["stop_us"]
        board = [{**{k: row[k] for k in ("rank", "nickname", "answer1", "answer2", "score1", "score2", "total")},
                  "answered_s": None if row["finished_us"] is None else (row["finished_us"] - stop) // 1000 / 1000}
                 for row in r.pop("leaderboard")]
        return {"type": "results", **r, "leaderboard": board}

    def admin_status(self):
        """For the admin page. No counts before Reveal: the admin screen may be projected.
        While A, B, C are secret the watermark and its lag are left out: the watermark is
        the stamp of the newest of their starts, so the lag drops at each one."""
        r = self.row
        now = self.now_us()
        ok, offset_ms, age = self.clock_status()
        answers = self.db.answers(self.game_id)
        lag = None if self.watermark_us is None else (now - self.watermark_us) / US
        hidden = r["state"] in security.HIDDEN
        late = self.late_starts()
        refused = self.start_refused() if r["state"] == "lobby" else None
        status = {
            "type": "admin", "game_id": r["id"], "state": r["state"], "pin": r["pin"],
            "players": self.db.player_count(r["id"]),
            "answers": {str(q): sum(1 for a in answers if a[1] == q) for q in (1, 2)},
            "start_us": r["start_us"], "stop_us": r["stop_us"], "deadline_us": r["deadline_us"],
            "window": list(window(r["start_us"], r["stop_us"])) if r["stop_us"] else None,
            "clock": {"ok": ok, "offset_ms": offset_ms, "age_s": age,
                      "limit_ms": self.settings.offset_limit_ms},
            "watermark_us": None if hidden else self.watermark_us,
            "watermark_lag_s": None if hidden else lag,
            "counts_final": self.counts_final(),
            "warning": self.counts_warning(),
            "late_warning": late_text(late),
            "late_starts": None if hidden else late,
            "start_refused": refused,
            "can": {"new_game": r["state"] in ENDED, "start": r["state"] == "lobby" and not refused,
                    "stop": r["state"] == "running",
                    "reveal": r["state"] == "locked" and self.counts_final(),
                    "discard": r["state"] not in ENDED},
            "server_time_us": now,
        }
        return status
