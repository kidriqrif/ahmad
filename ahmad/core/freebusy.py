"""Is the owner busy right now? (spec/SPEC-computer-control.md, "Calling the owner".) Asks Google Calendar
one question, free or busy for the next minute on the owner's own calendar, and never reads an event's name,
time or guests: the only permission it asks for is the narrow `calendar.freebusy` one. The refresh token is a
key to that one answer, so it never goes into an error, a log or the audit log.

The owner signs in once, in their own terminal:  python -m ahmad.core.freebusy login"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from ahmad.core import oauth
from ahmad.core.config import Settings
from ahmad.core.oauth import Unreadable  # noqa: F401  (callers and tests catch it from here)

FREEBUSY_URL = "https://www.googleapis.com/calendar/v3/freeBusy"
SCOPE = "https://www.googleapis.com/auth/calendar.freebusy"
WHAT = "the calendar"
DEFAULT_ENV = Path.home() / ".ahmad-staging" / "ahmad.env"


def _values(s: Settings) -> tuple[str, str, str]:
    return (
        s.google_calendar_client_id.strip(),
        oauth.secret(s.google_calendar_client_secret),
        oauth.secret(s.google_calendar_refresh_token),
    )


def configured(s: Settings) -> bool:
    return all(_values(s))


def partial(s: Settings) -> bool:
    """Some calendar settings but not all: a setup that was started and not finished (or half deleted)."""
    values = _values(s)
    return any(values) and not all(values)


async def _busy(
    client_id: str, client_secret: str, refresh_token: str, transport: httpx.AsyncBaseTransport | None
) -> bool:
    async with httpx.AsyncClient(timeout=oauth.TIMEOUT, transport=transport) as client:
        token = await oauth.access_token(client, client_id, client_secret, refresh_token, WHAT)
        start = datetime.now(UTC)
        answer = await oauth.ask(
            client,
            FREEBUSY_URL,
            WHAT,
            headers={"Authorization": f"Bearer {token}"},
            json={
                "timeMin": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "timeMax": (start + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "items": [{"id": "primary"}],
            },
        )
    calendars = answer.get("calendars")
    primary = calendars.get("primary") if isinstance(calendars, dict) else None
    if not isinstance(primary, dict) or primary.get("errors") or not isinstance(primary.get("busy"), list):
        raise Unreadable("the calendar did not answer")
    return bool(primary["busy"])


async def busy(s: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> bool:
    """True if the owner's calendar has an event that blocks the next minute. Raises Unreadable otherwise."""
    return await _busy(*_values(s), transport)


def _cmd_login(env_file: Path, **kwargs: Any) -> int:
    """Sign in once and append the three settings to env_file. Takes the keyword arguments of oauth.login."""

    async def verify(client_id: str, client_secret: str, refresh: str, transport) -> str:
        free_or_busy = await _busy(client_id, client_secret, refresh, transport)
        return f"the calendar answered: you are {'busy' if free_or_busy else 'free'} right now"

    return oauth.login(
        env_file,
        prefix="GOOGLE_CALENDAR_",
        scope=SCOPE,
        hint="Sign in with the Google account whose calendar Ahmad may check (it learns free or busy only).",
        what=WHAT,
        verify=verify,
        **kwargs,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ahmad.core.freebusy", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="sign in to Google and save the calendar settings").add_argument(
        "--env-file", type=Path, default=DEFAULT_ENV
    )
    return _cmd_login(parser.parse_args(argv).env_file)


if __name__ == "__main__":
    raise SystemExit(main())
