"""When the owner's agents run by themselves (spec/SPEC-agents.md): one schedule for each, with its days
and its time. What is stored and what is due is here; server.py runs them."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from ahmad.core.store import now

MAX_RUNS = 6  # a day, of those nobody asked for at that moment
RETRY = timedelta(minutes=15)  # a laptop that just woke up often has no internet yet
TRIES = 3


def rows(conn: sqlite3.Connection, agent: str = "") -> list[dict]:
    """Those of one agent, or all, the earliest in the day first."""
    found = conn.execute(
        "SELECT * FROM schedules WHERE ? IN ('', agent) ORDER BY at, agent", (agent,)
    ).fetchall()
    return [dict(r) for r in found]


def put(conn: sqlite3.Connection, agent: str, days: str, at: str, request: str, t: datetime) -> None:
    """Set it, in place of an earlier one. A time that has passed today counts from the next day on."""
    conn.execute(
        "INSERT OR REPLACE INTO schedules(agent, days, at, request, last) VALUES (?,?,?,?,?)",
        (agent, days, at, request, _passed(at, t)),
    )


def switch(conn: sqlite3.Connection, agent: str, on: bool, t: datetime) -> None:
    for r in rows(conn, agent):
        if r["off"] == on:
            conn.execute(
                "UPDATE schedules SET off=?, waiting=NULL, last=max(last, ?) WHERE agent=?",
                (int(not on), _passed(r["at"], t) if on else "", r["agent"]),
            )


def remove(conn: sqlite3.Connection, agent: str) -> None:
    conn.execute("DELETE FROM schedules WHERE agent=?", (agent,))


def due(r: dict, t: datetime) -> bool:
    """Once on its day, from its time on: one that was missed comes as soon as the laptop is back, if it is
    still the same day."""
    return str(t.weekday()) in r["days"] and r["at"] <= f"{t:%H:%M}" and r["last"] != t.date().isoformat()


def started(conn: sqlite3.Connection, agent: str, t: datetime) -> None:
    """Noted before it runs, so that a crash cannot run it over and over."""
    conn.execute("UPDATE schedules SET last=? WHERE agent=?", (t.date().isoformat(), agent))


def wait(conn: sqlite3.Connection, agent: str, approval: int | None) -> None:
    """It goes on after the owner's yes to this approval."""
    conn.execute("UPDATE schedules SET waiting=? WHERE agent=?", (approval, agent))


def waiting(conn: sqlite3.Connection) -> set[int]:
    return {r["waiting"] for r in rows(conn) if r["waiting"]}


def refused(conn: sqlite3.Connection, r: dict) -> bool:
    """Whether no yes will come any more to the approval it waits for."""
    found = conn.execute("SELECT decision, decided FROM approvals WHERE id=?", (r["waiting"],)).fetchone()
    if found is None:
        return True
    # what was read after the yes is kept in memory only: after a restart it is not there any more
    if found["decision"] == "approved":
        return found["decided"] < now(-timedelta(minutes=10))
    return found["decision"] is not None


def runs_today(conn: sqlite3.Connection, t: datetime) -> int:
    since = datetime(t.year, t.month, t.day).astimezone(UTC)  # by the wall clock: summer time can start today
    return conn.execute(
        "SELECT count(*) FROM audit WHERE ts >= ? AND kind='agent.run' AND decision='scheduled'",
        (since.isoformat(timespec="seconds"),),
    ).fetchone()[0]


def _passed(at: str, t: datetime) -> str:
    return t.date().isoformat() if at <= f"{t:%H:%M}" else ""
