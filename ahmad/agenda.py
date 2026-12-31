"""The owner's Google Calendar, read only, from its secret iCal address (spec/SPEC-calendar.md).

No model sees any of it, except when the owner asks an agent that needs it (agents.py): the code here forms
the sentence. The address, titles and server text go into no
log, audit row or exception text. The file is parsed in a child process (`python -m ahmad.agenda`), because
anyone's invite can hold a rule that repeats every second, and a thread can't be stopped.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import httpx

from ahmad.brains import scrubbed_env
from ahmad.policy import Action, Failed

# raw escapes, NUL, bidi overrides
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO line holds the whole address

_DAY = r"(?:today|tomorrow|this week|(?:(?:on|this) )?(?:mon|tues|wednes|thurs|fri|satur|sun)day)"
_SPAN = re.compile(
    rf"^(?:(?:whats|what is) on (?:my )?(?:calendar|schedule)(?: (?:for )?(?P<a>{_DAY}))?"
    rf"|(?:whats|what is) on (?:for )?(?P<b>{_DAY})"
    r"|what (?:do i have|have i got)(?: on)?(?: (?:my )?(?:calendar|schedule))?"
    rf"(?: (?:for|on))? (?P<c>{_DAY})"
    rf"|am i (?:free|busy)(?: (?:for|on))? (?P<d>{_DAY}))(?: please)?$"
)
_NEXT = re.compile(
    r"^(?:(?:whens|when is) (?:my )?next|(?:(?:whats|what is) )?my next) (meeting|event|appointment)"
    r"(?: please)?$"
)
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
AHEAD = 60  # days searched for the next one
SPOKEN = 5  # events read out
TITLE_CHARS = 60
MAX_BYTES = 10_000_000  # years of history fit in a few MB
FETCH_WAIT = 10  # seconds for the whole download
PARSE_WAIT = 45  # seconds for the child: a made-up 3.6 MB calendar took 12 on this laptop
NOT_SET = "I haven't got your calendar yet. Put its secret iCal address in my settings, as the read me says."
UNREADABLE = "I couldn't read your calendar just now."


def match(n: str) -> Action | None:
    """A normalised transcript that asks for the calendar, whole sentences only."""
    if m := _SPAN.match(n):
        said = m["a"] or m["b"] or m["c"] or m["d"] or "today"
        day = re.sub(r"^(?:on |this (?!week))", "", said)
    elif m := _NEXT.match(n):
        day = f"next {m[1]}"
    else:
        return None
    return Action("read.calendar", target=day, summary="read you your calendar")


async def _fetch(address: str) -> bytes:
    """The whole file or nothing: a calendar cut short would say the owner is free."""
    try:
        u = httpx.URL(address)
        if u.scheme != "https" or u.host != "calendar.google.com" or u.userinfo or u.port:
            raise Failed(UNREADABLE)
        async with (
            asyncio.timeout(FETCH_WAIT),
            httpx.AsyncClient() as c,
            c.stream("GET", u, timeout=6, follow_redirects=False) as r,
        ):
            if r.status_code != 200:
                raise Failed(UNREADABLE)
            body = bytearray()
            async for part in r.aiter_bytes():
                body += part
                if len(body) > MAX_BYTES:
                    raise Failed(UNREADABLE)
    except Exception:  # any of their texts may hold the address
        raise Failed(UNREADABLE) from None
    return bytes(body)


async def _events(data: bytes, start: datetime, end: datetime, mode: str) -> dict:
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            *("-P", "-X", "utf8", "-m", "ahmad.agenda", start.isoformat(), end.isoformat(), mode),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,  # a traceback would quote the calendar
            cwd=Path.home(),
            env=scrubbed_env(),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        async with asyncio.timeout(PARSE_WAIT):
            out, _ = await proc.communicate(data)
        if proc.returncode:
            raise Failed(UNREADABLE)
        return json.loads(out)
    except (OSError, TimeoutError, ValueError):
        raise Failed(UNREADABLE) from None
    finally:
        if proc and proc.returncode is None:  # too slow, or "stop"
            proc.kill()
            await proc.wait()


def _span(target: str, now: datetime) -> tuple[datetime, datetime, str]:
    """From when to when, and how that is said."""
    first = now.date()
    if target.startswith("next "):
        start, days, said = now, AHEAD + 1, ""
    elif target == "this week":
        days, said = 7 - first.weekday(), "this week"
    elif target in ("today", "tomorrow"):
        first += timedelta(days=target == "tomorrow")
        days, said = 1, target
    else:
        first += timedelta(days=(_WEEKDAYS.index(target) - first.weekday()) % 7)
        days, said = 1, f"on {target.title()}"
    midnight = lambda d: datetime.combine(d, time()).astimezone()  # noqa: E731
    if not target.startswith("next "):
        start = midnight(first)
    return start, midnight(first + timedelta(days=days)), said


async def answer(address: str, a: Action) -> str:
    from ahmad.skills import _dot, _spoken_clock, spoken_when  # skills imports this module

    if not address:
        raise Failed(NOT_SET)
    now = datetime.now().astimezone()
    start, end, said = _span(a.target, now)
    kind = a.target.removeprefix("next ")
    mode = "span" if said else "meeting" if kind == "meeting" else "next"
    got = await _events(await _fetch(address), start, end, mode)
    total, events = got["total"], got["events"]
    if not said:
        if not events:
            return f"There's no {kind} on your calendar in the next {AHEAD} days."
        begin, title = events[0]
        if len(begin) == 10:  # a date alone: all day
            d = date.fromisoformat(begin)
            when = "tomorrow" if (d - now.date()).days == 1 else f"on {d:%A}, {d.day} {d:%B}"
            return f"Your next {kind} is {title}, all day {when}."
        return _dot(f"Your next {kind} is {title}, {spoken_when(datetime.fromisoformat(begin))}")
    if not total:
        return f"There's nothing on your calendar {said}."
    items = []
    for begin, title in events:
        all_day = len(begin) == 10
        when = date.fromisoformat(begin) if all_day else datetime.fromisoformat(begin)
        day = when if all_day else when.date()
        began_before = day < start.date()
        label = ""
        if said == "this week":
            day = max(day, start.date())
            label = " today" if day == now.date() else f" on {day:%A}"
        if all_day:
            items.append(f"{title}, all day{label}")
        elif began_before:
            items.append(f"{title}, which started earlier")
        else:
            items.append(f"{title}{label} at {_spoken_clock(when)}")
    more = f", and {total - len(items)} more" if total > len(items) else ""
    things = f"{total} things" if total > 1 else "one thing"
    return _dot(f"You've got {things} on your calendar {said}: {', then '.join(items)}{more}")


# ---- the child ---------------------------------------------------------------------------------------------


def _parse(data: bytes, start: datetime, end: datetime, mode: str) -> dict:
    """How many events there are between `start` and `end`, and the first few as [start, title]. A start
    that is a date alone is an all-day event."""
    import icalendar
    import recurring_ical_events

    text = data.removeprefix(b"\xef\xbb\xbf").strip()
    if not (text.startswith(b"BEGIN:VCALENDAR") and text.endswith(b"END:VCALENDAR")):
        raise ValueError("not a whole calendar")  # an error page, or a file cut short
    found = []
    for e in recurring_ical_events.of(icalendar.Calendar.from_ical(text)).between(start, end):
        if str(e.get("STATUS", "")).upper() == "CANCELLED":
            continue
        begin = e["DTSTART"].dt
        finish = e["DTEND"].dt if "DTEND" in e else None
        if isinstance(begin, datetime):
            begin = begin.astimezone()  # a time with no zone is the laptop's
            finish = finish.astimezone() if finish else begin
            inside = begin < end and (finish > start or begin >= start)
            upcoming = begin > start
            order = begin
        else:
            finish = finish or begin + timedelta(days=1)  # the end date is the day after the last one
            inside = begin < end.date() and finish > start.date()
            upcoming = begin > start.date() and mode != "meeting"  # a holiday is no meeting
            order = datetime.combine(begin, time()).astimezone()
        if inside and (mode == "span" or upcoming):
            title = " ".join(CONTROL.sub(" ", str(e.get("SUMMARY", ""))).split())
            title = title[:TITLE_CHARS].rstrip(" .?!,") or "something with no title"
            found.append((order, begin.isoformat(), title))
    found.sort()
    return {"total": len(found), "events": [x[1:] for x in found[:SPOKEN]]}


if __name__ == "__main__":
    _start, _end = map(datetime.fromisoformat, sys.argv[1:3])
    json.dump(_parse(sys.stdin.buffer.read(), _start, _end, sys.argv[3]), sys.stdout)
