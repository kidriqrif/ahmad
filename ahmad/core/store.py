"""The one SQLite helper: schema migrations, the append-only audit log, halt state, reminders."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ahmad.core import win32

# Each entry migrates from version i to i+1. Append only; never edit a shipped entry.
MIGRATIONS = [
    """
    CREATE TABLE audit(
      id INTEGER PRIMARY KEY,
      ts TEXT NOT NULL,
      actor TEXT NOT NULL,
      kind TEXT NOT NULL,
      level INTEGER,
      decision TEXT NOT NULL,
      detail TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
      BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
    CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
      BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
    CREATE TABLE state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE reminders(
      id INTEGER PRIMARY KEY,
      due TEXT NOT NULL,
      text TEXT NOT NULL,
      created TEXT NOT NULL,
      delivered TEXT,
      cancelled TEXT
    );
    """,
    """
    CREATE TABLE approvals(
      id INTEGER PRIMARY KEY,
      kind TEXT NOT NULL,
      action TEXT NOT NULL,
      reason TEXT NOT NULL,
      created TEXT NOT NULL,
      expires TEXT NOT NULL,
      decided TEXT,
      decision TEXT
    );
    CREATE TABLE undo(
      id INTEGER PRIMARY KEY,
      inverse TEXT NOT NULL,
      created TEXT NOT NULL,
      expires TEXT NOT NULL,
      undone TEXT
    );
    """,
    """
    ALTER TABLE approvals ADD COLUMN urgent INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE approvals ADD COLUMN alerts INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE approvals ADD COLUMN alerted TEXT;
    """,
    """
    ALTER TABLE approvals ADD COLUMN rings INTEGER NOT NULL DEFAULT 0;
    """,
    """
    CREATE TABLE videos(
      id INTEGER PRIMARY KEY,
      created TEXT NOT NULL,
      angle INTEGER NOT NULL,
      state TEXT NOT NULL,
      title TEXT NOT NULL DEFAULT '',
      description TEXT NOT NULL DEFAULT '',
      tries INTEGER NOT NULL DEFAULT 0,
      sha TEXT NOT NULL DEFAULT '',
      youtube TEXT NOT NULL DEFAULT '',
      uploaded TEXT
    );
    """,
    """
    CREATE TABLE posts(
      video INTEGER NOT NULL,
      platform TEXT NOT NULL,
      state TEXT NOT NULL,
      post_id TEXT NOT NULL DEFAULT '',
      tries INTEGER NOT NULL DEFAULT 0,
      at TEXT,
      PRIMARY KEY(video, platform)
    );
    """,
    """
    CREATE INDEX audit_ts ON audit(ts);
    """,
    """
    ALTER TABLE videos ADD COLUMN about TEXT NOT NULL DEFAULT '';
    ALTER TABLE videos ADD COLUMN public INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE videos ADD COLUMN views INTEGER;
    ALTER TABLE videos ADD COLUMN watched REAL;
    """,
    """
    ALTER TABLE reminders ADD COLUMN call INTEGER NOT NULL DEFAULT 0;
    """,
    # the weekdays it comes on, Monday 0: "0123456", "4". Empty: once
    """
    ALTER TABLE reminders ADD COLUMN repeat TEXT NOT NULL DEFAULT '';
    """,
    # when the agents run by themselves (schedules.py): `at` is the local time, `last` the day it last ran,
    # `waiting` an approval. Two are on from the start (owner, 2027-01-01), from the day after this
    """
    CREATE TABLE schedules(
      agent TEXT PRIMARY KEY,
      days TEXT NOT NULL,
      at TEXT NOT NULL,
      request TEXT NOT NULL DEFAULT '',
      last TEXT NOT NULL DEFAULT '',
      waiting INTEGER,
      off INTEGER NOT NULL DEFAULT 0
    );
    INSERT INTO schedules(agent, days, at, last) VALUES
      ('chief-of-staff', '01234', '08:00', date('now', 'localtime')),
      ('promise-keeper', '01234', '17:00', date('now', 'localtime'));
    """,
]
VERSION = len(MIGRATIONS)
ACTORS = {"owner", "core", "claude", "nim", "haiku", "ahmadctl"}


def now(after: timedelta = timedelta(0)) -> str:
    """UTC, ISO, to the second: rows compare as strings."""
    return (datetime.now(UTC) + after).isoformat(timespec="seconds")


def turns(due: datetime, repeat: str, at: datetime) -> tuple[datetime, datetime]:
    """Of a repeat due at `due`: the last time it was due by `at` (or `due`), and the first after `at`."""
    if not repeat or set(repeat) - set("0123456"):
        raise ValueError(f"not a repeat: {repeat!r}")
    last, day = due, due.astimezone().replace(tzinfo=None)  # the wall clock, so summer time moves nothing
    while True:
        day += timedelta(days=1)
        if str(day.weekday()) in repeat:
            t = day.astimezone(UTC)
            if t.astimezone().replace(tzinfo=None) != day:
                continue  # the clocks skip that time on that day: moving it would move every one after it
            if t > at:
                return last, t
            last = t


def repeat_words(repeat: str) -> str:
    """ "every day", "every weekday", "every Friday", or nothing for what comes once."""
    if not repeat:
        return ""
    names = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
    return "every " + ({"0123456": "day", "01234": "weekday"}.get(repeat) or names[int(repeat)])


def open_store(path: Path) -> sqlite3.Connection:
    """Open (and create or migrate) the DB. The file and its -wal/-shm are private to this account."""
    win32.make_private_dir(path.parent)  # whatever SQLite creates in it is private from the first moment
    if others := win32.others_with_access(path.parent):
        # closing the files afterwards would not close a handle someone had already opened
        raise PermissionError(
            f"{path.parent} is also open to {', '.join(others)}, so Ahmad keeps no database there. "
            "`ahmad doctor` shows the repair."
        )
    conn = sqlite3.connect(path, isolation_level=None)  # autocommit; BEGIN where needed
    conn.execute("PRAGMA journal_mode=WAL")
    conn.row_factory = sqlite3.Row
    _migrate(conn)
    for p in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):  # after migrating: the WAL files exist now
        if p.exists():
            win32.make_private(p)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    v = conn.execute("PRAGMA user_version").fetchone()[0]
    for i in range(v, VERSION):
        # the write lock: a second process waits here instead of failing later
        conn.execute("BEGIN IMMEDIATE")
        try:
            # another process (core and ahmadctl start together) may have done this step while we waited
            if conn.execute("PRAGMA user_version").fetchone()[0] <= i:
                # executescript would commit our BEGIN; run statements one by one instead
                for stmt in _split(MIGRATIONS[i]):
                    conn.execute(stmt)
                conn.execute(f"PRAGMA user_version={i + 1}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise


def _split(script: str) -> list[str]:
    out, buf = [], ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    return [s for s in out if s]


def audit(
    conn: sqlite3.Connection, actor: str, kind: str, decision: str, level: int | None = None, **detail
) -> None:
    assert actor in ACTORS, actor
    conn.execute(
        "INSERT INTO audit(ts, actor, kind, level, decision, detail) VALUES (?,?,?,?,?,?)",
        (now(), actor, kind, level, decision, json.dumps(detail, default=str)),
    )


def get_state(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO state(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def is_halted(conn: sqlite3.Connection) -> bool:
    return get_state(conn, "halt") == "1"


def is_paused(conn: sqlite3.Connection) -> bool:
    return get_state(conn, "autonomy_paused") == "1"
