"""SQLite (WAL) schema and queries.

All access happens on the event loop thread (every route is `async def`), so one
connection is enough. Event ids are unique: a start already stored is ignored, even
after JetStream's 24 h duplicate window.
"""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id          TEXT NOT NULL UNIQUE,     -- the journal cursor
    kind        TEXT NOT NULL,            -- game | project
    job         TEXT NOT NULL,
    ts_us       INTEGER NOT NULL,         -- the journal stamp: event time
    host        TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    seq         INTEGER NOT NULL,         -- JetStream sequence
    received_us INTEGER NOT NULL          -- when the app stored it (event age only)
);
CREATE INDEX IF NOT EXISTS events_by_time ON events (kind, ts_us);
CREATE TABLE IF NOT EXISTS games (
    id          INTEGER PRIMARY KEY,
    pin         TEXT NOT NULL,
    state       TEXT NOT NULL,
    created_us  INTEGER NOT NULL,
    start_us    INTEGER,
    stop_us     INTEGER,
    deadline_us INTEGER,
    locked_us   INTEGER,
    revealed_us INTEGER,
    results     TEXT                      -- JSON, written once at Reveal
);
CREATE TABLE IF NOT EXISTS transitions (
    game_id INTEGER NOT NULL REFERENCES games (id),
    state   TEXT NOT NULL,
    at_us   INTEGER NOT NULL,             -- server time
    by      TEXT NOT NULL                 -- admin | deadline | restart | startup
);
CREATE TABLE IF NOT EXISTS players (
    id           TEXT PRIMARY KEY,
    game_id      INTEGER NOT NULL REFERENCES games (id),
    nickname     TEXT NOT NULL,
    nickname_key TEXT NOT NULL,           -- casefolded: nicknames are unique ignoring case
    joined_us    INTEGER NOT NULL,
    UNIQUE (game_id, nickname_key)
);
CREATE TABLE IF NOT EXISTS answers (
    player_id   TEXT NOT NULL REFERENCES players (id),
    question    INTEGER NOT NULL CHECK (question IN (1, 2)),
    value       INTEGER NOT NULL CHECK (value BETWEEN 0 AND 9999),
    received_us INTEGER NOT NULL,
    PRIMARY KEY (player_id, question)     -- one answer per question, never replaced
);
"""

GAME_FIELDS = {"state", "start_us", "stop_us", "deadline_us", "locked_us", "revealed_us", "results"}


class DB:
    def __init__(self, path):
        path = str(path)
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        self.conn.executescript(SCHEMA)

    def close(self):
        self.conn.close()

    @contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    # ---- events --------------------------------------------------------------------

    def add_events(self, rows):
        """Store (id, kind, job, ts_us, host, note, seq, received_us) rows; return the new ones."""
        new = []
        with self.tx() as c:
            for row in rows:
                cur = c.execute("INSERT OR IGNORE INTO events (id, kind, job, ts_us, host, note, seq, "
                                "received_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
                if cur.rowcount == 1:
                    new.append(row)
        return new

    def game_starts(self, lo_us, hi_us):
        """(job, ts_us) of the game-job starts stamped in [lo_us, hi_us), in time order."""
        cur = self.conn.execute("SELECT job, ts_us FROM events WHERE kind = 'game' AND ts_us >= ? "
                                "AND ts_us < ? ORDER BY ts_us", (lo_us, hi_us))
        return [(r["job"], r["ts_us"]) for r in cur]

    def starts(self, kind, lo_us, hi_us):
        """[job, ts_us] of the starts of one kind ("game" or "project") stamped in [lo_us, hi_us)."""
        cur = self.conn.execute("SELECT job, ts_us FROM events WHERE kind = ? AND ts_us >= ? "
                                "AND ts_us < ? ORDER BY ts_us", (kind, lo_us, hi_us))
        return [[r["job"], r["ts_us"]] for r in cur]

    def count_events(self):
        return self.conn.execute("SELECT count(*) FROM events").fetchone()[0]

    # ---- games ---------------------------------------------------------------------

    def current_game(self):
        row = self.conn.execute("SELECT * FROM games ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def new_game(self, pin, now_us, by):
        with self.tx() as c:
            game_id = c.execute("INSERT INTO games (pin, state, created_us) VALUES (?, 'lobby', ?)",
                                (pin, now_us)).lastrowid
            c.execute("INSERT INTO transitions VALUES (?, 'lobby', ?, ?)", (game_id, now_us, by))
        return game_id

    def move(self, game_id, state, now_us, by, **fields):
        """Set the game's state (and other fields) and log the move, in one transaction.
        Field names go into the SQL text, so only the known ones are allowed."""
        unknown = set(fields) - GAME_FIELDS
        if unknown:
            raise ValueError(f"not a game field: {sorted(unknown)}")
        fields["state"] = state
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE games SET {sets} WHERE id = ?", (*fields.values(), game_id))
            c.execute("INSERT INTO transitions VALUES (?, ?, ?, ?)", (game_id, state, now_us, by))

    def transitions(self, game_id):
        cur = self.conn.execute("SELECT state, at_us, by FROM transitions WHERE game_id = ? "
                                "ORDER BY rowid", (game_id,))
        return [dict(r) for r in cur]

    # ---- players and answers ---------------------------------------------------------

    def add_player(self, player_id, game_id, nickname, key, now_us):
        """Raises sqlite3.IntegrityError if the nickname is taken in this game."""
        with self.tx() as c:
            c.execute("INSERT INTO players VALUES (?, ?, ?, ?, ?)",
                      (player_id, game_id, nickname, key, now_us))

    def player(self, player_id):
        row = self.conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
        return dict(row) if row else None

    def players(self, game_id):
        cur = self.conn.execute("SELECT id, nickname, joined_us FROM players WHERE game_id = ? "
                                "ORDER BY joined_us, id", (game_id,))
        return [tuple(r) for r in cur]

    def player_count(self, game_id):
        return self.conn.execute("SELECT count(*) FROM players WHERE game_id = ?", (game_id,)).fetchone()[0]

    def add_answer(self, player_id, question, value, now_us):
        """Raises sqlite3.IntegrityError if this question is already answered."""
        with self.tx() as c:
            c.execute("INSERT INTO answers VALUES (?, ?, ?, ?)", (player_id, question, value, now_us))

    def answers(self, game_id):
        """(player_id, question, value, received_us) of every answer in the game."""
        cur = self.conn.execute("SELECT a.player_id, a.question, a.value, a.received_us FROM answers a "
                                "JOIN players p ON p.id = a.player_id WHERE p.game_id = ? "
                                "ORDER BY a.received_us", (game_id,))
        return [tuple(r) for r in cur]

    def player_answers(self, player_id):
        cur = self.conn.execute("SELECT question, value, received_us FROM answers WHERE player_id = ?",
                                (player_id,))
        return {r["question"]: (r["value"], r["received_us"]) for r in cur}
