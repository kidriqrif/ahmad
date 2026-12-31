"""The read-only dashboard snapshot the owner's window asks for over the pipe.

Only counts, states, times and kinds leave here, plus the owner's own reminder text and video titles. Never an
audit detail, an approval's action or reason, a video description, or any token, key, chat id or address.
Nothing is written and nothing is audited: the window asks every few seconds."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta

from ahmad.core import crosspost, freebusy, notify, ringer, youtube
from ahmad.core.config import Settings
from ahmad.core.store import get_state, is_halted, now, repeat_words

# what he does unasked: skills.py turns each on and off
HABITS = ("brief", "checkin", "plan", "warnings", "video", "dim")


def _cut(text, n: int) -> str:
    """Free text is cut so one snapshot stays far below the window's 64 KB line limit."""
    return str(text)[:n]


def snapshot(conn: sqlite3.Connection, s: Settings, started: datetime) -> dict:
    """Everything the dashboard shows, as plain JSON-safe data. Run it on the thread that owns `conn`."""
    day = now(-timedelta(days=1))
    # waiting means what send_alerts means: not decided, not yet expired
    n_wait, n_urgent, first = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(urgent=1), 0), MIN(created) FROM approvals"
        " WHERE decided IS NULL AND expires > ?",
        (now(),),
    ).fetchone()
    counts = {"making": 0, "rendered": 0, "uploaded": 0, "failed": 0}
    for state, n in conn.execute("SELECT state, COUNT(*) FROM videos GROUP BY state"):
        state = "making" if state == "uploading" else state
        if state in counts:
            counts[state] += n
    posts = {n: {"waiting": 0, "posted": 0, "failed": 0} for n in crosspost.wanted(s)}
    for platform, state, n in conn.execute("SELECT platform, state, COUNT(*) FROM posts GROUP BY 1, 2"):
        state = "waiting" if state == "posting" else state
        if platform in posts and state in posts[platform]:  # a state it does not know is counted nowhere
            posts[platform][state] += n
    # the code writes refused_halt, refused_unverified, ring failed and so on, not just refused and failed
    total, refused, failed = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(decision LIKE 'refused%'), 0),"
        " COALESCE(SUM(decision LIKE '%failed' AND decision NOT LIKE 'refused%'), 0)"
        " FROM audit WHERE ts > ?",
        (day,),
    ).fetchone()
    return {
        "at": now(),
        "core": {
            "halted": is_halted(conn),
            "uptime_s": int((datetime.now(started.tzinfo) - started).total_seconds()),
        },
        "ahmad": {
            "habits": {h: get_state(conn, f"{h}.off") != "1" for h in HABITS},
            "lessons": len(json.loads(get_state(conn, "computer.lessons") or "[]")),
        },
        "links": {
            "telegram": notify.configured(s),
            "calendar": freebusy.configured(s),
            "youtube": youtube.configured(s),
            "ringer": ringer.configured(s),
            "nvidia": s.nvidia_api_key is not None,
        },
        "approvals": {
            "waiting": n_wait,
            "urgent": n_urgent,
            "oldest_s": int((datetime.now(UTC) - datetime.fromisoformat(first)).total_seconds())
            if first
            else None,
        },
        "reminders": [
            {
                "due": r["due"],
                "text": _cut(r["text"], 200),
                "repeat": repeat_words(r["repeat"]),
            }
            for r in conn.execute(
                # a held answer is due the moment it is made (Server.hold); a real reminder is due later.
                # The next timer is in the list whatever comes before it: the pill counts it down
                "WITH next AS (SELECT id, due, text, repeat FROM reminders WHERE delivered IS NULL"
                " AND cancelled IS NULL AND due > created AND call<2)"
                " SELECT due, text, repeat FROM next WHERE id IN (SELECT id FROM next ORDER BY due LIMIT 5)"
                " OR id = (SELECT id FROM next WHERE text GLOB 'Your * timer is done.' ORDER BY due LIMIT 1)"
                " ORDER BY due"
            )
        ],
        "videos": {
            "configured": youtube.configured(s),
            "privacy": youtube.privacy(s),
            "today": conn.execute("SELECT COUNT(*) FROM videos WHERE uploaded > ?", (day,)).fetchone()[0],
            "counts": counts,
            "posts": posts,
            "recent": [
                {
                    "id": r["id"],
                    "state": _cut(r["state"], 60),
                    "title": _cut(r["title"], 120),
                    "link": f"https://youtu.be/{_cut(r['youtube'], 60)}"
                    if r["state"] == "uploaded" and r["youtube"]
                    else "",
                    "at": r["uploaded"] or r["created"],
                }
                for r in conn.execute(
                    "SELECT id, state, title, youtube, uploaded, created FROM videos ORDER BY id DESC LIMIT 6"
                )
            ],
        },
        "activity": {
            "day": {"total": total, "refused": refused, "failed": failed},
            "recent": [
                {
                    "ts": r["ts"],
                    "actor": _cut(r["actor"], 60),
                    "kind": _cut(r["kind"], 60),
                    "decision": _cut(r["decision"], 60),
                }
                for r in conn.execute(
                    "SELECT ts, actor, kind, decision FROM audit WHERE ts > ? ORDER BY id DESC LIMIT 12",
                    (day,),
                )
            ],
        },
    }
