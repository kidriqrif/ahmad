"""What Ahmad says without being asked: a low battery, a nearly full drive, the morning brief, the
evening check-in and the week's plan for Laree.

Decisions only: server.py calls these once a minute and holds what they return for the laptop, where it is
spoken and shown like a reminder. Each one keeps a note in the state table so a restart repeats nothing.
What they say never leaves the laptop. To write the plan, the owner's notes about Laree go to the online
model (PRIVACY.md).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from ahmad.core.store import get_state, set_state

BATTERY_LEVELS = (20, 10)  # percent: one word at each, once per time on battery, at any hour
LOW_DISK = 10 * 2**30  # bytes free
BRIEF_FROM, BRIEF_UNTIL = 8, 12  # local hours: a laptop first used later than that gets no brief
CHECKIN_FROM, CHECKIN_UNTIL = 18, 22  # the evening check-in, the same way
QUIET_FROM = 22  # local hour: the drive is not mentioned from then until the brief window opens
HERE = timedelta(minutes=15)  # the brief waits for the owner to have asked something this recently
RETRY = timedelta(minutes=15)  # a brief that failed is tried again no sooner than this


def warnings(conn: sqlite3.Connection, charge: tuple[int, bool] | None, free: int, t: datetime) -> list[str]:
    """What is worth saying about the battery and the drive. `charge` and `free` are read from laptop.py.
    The drive is left alone at night and nothing is noted then, so it is said in the morning."""
    off = get_state(conn, "warnings.off") == "1"
    said = []
    if charge is not None:
        percent, plugged = charge
        warned = int(get_state(conn, "nudge.battery", "101"))
        if plugged:
            if warned != 101:  # also while the switch is off, so turning it on later starts fresh
                set_state(conn, "nudge.battery", "101")  # the next time on battery starts again
        elif not off and (level := min((x for x in BATTERY_LEVELS if percent <= x), default=101)) < warned:
            set_state(conn, "nudge.battery", str(level))
            said.append(f"Heads up, the battery's at {percent} percent and you're not plugged in.")
    today = t.date().isoformat()
    if (
        not off
        and free < LOW_DISK
        and BRIEF_FROM <= t.hour < QUIET_FROM
        and get_state(conn, "nudge.disk") != today
    ):
        set_state(conn, "nudge.disk", today)
        said.append(f"Your main drive is nearly full: only {free // 2**30} gigabytes are free.")
    return said


def _due(
    conn: sqlite3.Connection, t: datetime, seen: datetime | None, part: str, start: int, end: int
) -> bool:
    """True once a day, in its hours, after the owner has asked something inside them: not on the dot to an
    empty room, and not because of a question asked before the window opened. Not at all if they turned it
    off. `part` names its three notes in the state table: `off`, `last` (the day it was said) and `tried`
    (when it was last attempted, so one that keeps failing is not retried every minute)."""
    if tried := get_state(conn, f"{part}.tried"):
        if timedelta(0) <= t - datetime.fromisoformat(tried) < RETRY:
            return False
    return (
        get_state(conn, f"{part}.off") != "1"
        and start <= t.hour < end
        and seen is not None
        and t.replace(hour=start, minute=0, second=0, microsecond=0) <= seen
        and t - seen <= HERE
        and get_state(conn, f"{part}.last") != t.date().isoformat()
    )


def brief_due(conn: sqlite3.Connection, t: datetime, owner_seen: datetime | None) -> bool:
    return _due(conn, t, owner_seen, "brief", BRIEF_FROM, BRIEF_UNTIL)


def plan_due(conn: sqlite3.Connection, t: datetime, owner_seen: datetime | None) -> bool:
    """Laree's plan: the first weekday morning of a week that the owner is there."""
    last = get_state(conn, "plan.last")
    if t.weekday() > 4 or (last and datetime.fromisoformat(last).isocalendar()[:2] == t.isocalendar()[:2]):
        return False
    return _due(conn, t, owner_seen, "plan", BRIEF_FROM, BRIEF_UNTIL)


def checkin_due(conn: sqlite3.Connection, t: datetime, owner_seen: datetime | None) -> bool:
    return _due(conn, t, owner_seen, "checkin", CHECKIN_FROM, CHECKIN_UNTIL)
