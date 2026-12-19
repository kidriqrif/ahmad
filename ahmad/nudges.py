"""What Ahmad says without being asked: a low battery, a nearly full drive, the morning brief and the
evening check-in.

Decisions only: server.py calls these once a minute and holds what they return for the laptop, where it is
spoken and shown like a reminder. Each one keeps a note in the state table so a restart repeats nothing.
Nothing here ever leaves the laptop.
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


def warnings(conn: sqlite3.Connection, charge: tuple[int, bool] | None, free: int, t: datetime) -> list[str]:
    """What is worth saying about the battery and the drive. `charge` and `free` are read from laptop.py.
    The drive is left alone at night and nothing is noted then, so it is said in the morning."""
    if get_state(conn, "warnings.off") == "1":
        return []
    said = []
    if charge is not None:
        percent, plugged = charge
        warned = int(get_state(conn, "nudge.battery", "101"))
        if plugged:
            if warned != 101:
                set_state(conn, "nudge.battery", "101")  # the next time on battery starts again
        elif (level := min((x for x in BATTERY_LEVELS if percent <= x), default=101)) < warned:
            set_state(conn, "nudge.battery", str(level))
            said.append(f"Heads up, the battery's at {percent} percent and you're not plugged in.")
    today = t.date().isoformat()
    if free < LOW_DISK and BRIEF_FROM <= t.hour < QUIET_FROM and get_state(conn, "nudge.disk") != today:
        set_state(conn, "nudge.disk", today)
        said.append(f"Your main drive is nearly full: only {free // 2**30} gigabytes are free.")
    return said


def _due(
    conn: sqlite3.Connection, t: datetime, seen: datetime | None, part: str, start: int, end: int
) -> bool:
    """True once a day, in its hours, after the owner has first asked something: not on the dot to an empty
    room. Not at all if they turned it off. `part` names its two notes in the state table."""
    return (
        get_state(conn, f"{part}.off") != "1"
        and start <= t.hour < end
        and seen is not None
        and t - seen <= HERE
        and get_state(conn, f"{part}.last") != t.date().isoformat()
    )


def brief_due(conn: sqlite3.Connection, t: datetime, owner_seen: datetime | None) -> bool:
    return _due(conn, t, owner_seen, "brief", BRIEF_FROM, BRIEF_UNTIL)


def checkin_due(conn: sqlite3.Connection, t: datetime, owner_seen: datetime | None) -> bool:
    return _due(conn, t, owner_seen, "checkin", CHECKIN_FROM, CHECKIN_UNTIL)
