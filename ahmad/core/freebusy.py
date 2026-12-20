"""Is the owner busy right now? (spec/SPEC-computer-control.md, "Calling the owner".) Asks Google Calendar
one question, free or busy for the next minute on the owner's own calendar, and never reads an event's name,
time or guests: the only permission it asks for is the narrow `calendar.freebusy` one. The refresh token is a
key to that one answer, so it never goes into an error, a log or the audit log.

The owner signs in once, in their own terminal:  python -m ahmad.core.freebusy login"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import hashlib
import http.server
import re
import secrets
import time
import urllib.parse
import webbrowser
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from ahmad.core.config import Settings
from ahmad.core.importenv import append_lines

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105  (an address)
FREEBUSY_URL = "https://www.googleapis.com/calendar/v3/freeBusy"
SCOPE = "https://www.googleapis.com/auth/calendar.freebusy"
TIMEOUT = 15.0  # seconds, for each request
LOGIN_SECONDS = 300  # how long the sign-in window waits for the owner
DEFAULT_ENV = Path.home() / ".ahmad-staging" / "ahmad.env"
_KEY = re.compile(r"\s*(?:export\s+)?GOOGLE_CALENDAR_\w*\s*=\s*\S", re.IGNORECASE)  # a non-blank value


class Unreadable(Exception):
    """The calendar could not be read. The message is a fixed short reason, never server text or a secret."""


def _secret(value: Any) -> str:
    return value.get_secret_value().strip() if value else ""


def _values(s: Settings) -> tuple[str, str, str]:
    return (
        s.google_calendar_client_id.strip(),
        _secret(s.google_calendar_client_secret),
        _secret(s.google_calendar_refresh_token),
    )


def configured(s: Settings) -> bool:
    return all(_values(s))


def partial(s: Settings) -> bool:
    """Some calendar settings but not all: a setup that was started and not finished (or half deleted)."""
    values = _values(s)
    return any(values) and not all(values)


async def _ask(client: httpx.AsyncClient, url: str, **kwargs: Any) -> dict:
    """One POST whose answer is a JSON object. Any other outcome is Unreadable, with a fixed reason."""
    try:
        r = await client.post(url, **kwargs)
    except httpx.HTTPError:  # its text can hold the address, so it is not kept
        raise Unreadable("the calendar could not be reached") from None
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code in (400, 401, 403) and url == TOKEN_URL:
        raise Unreadable("Google refused the calendar sign-in; run the login again")
    if r.status_code != 200 or not isinstance(body, dict):
        raise Unreadable("the calendar did not answer")
    return body


async def _busy(
    client_id: str, client_secret: str, refresh_token: str, transport: httpx.AsyncBaseTransport | None
) -> bool:
    async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport) as client:
        token = await _ask(
            client,
            TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if not isinstance(token.get("access_token"), str):
            raise Unreadable("the calendar did not answer")
        start = datetime.now(UTC)
        answer = await _ask(
            client,
            FREEBUSY_URL,
            headers={"Authorization": f"Bearer {token['access_token']}"},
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
    return await _busy(
        s.google_calendar_client_id.strip(),
        _secret(s.google_calendar_client_secret),
        _secret(s.google_calendar_refresh_token),
        transport,
    )


class _Callback(http.server.BaseHTTPRequestHandler):
    """Takes the one request Google's redirect makes to the owner's own browser."""

    timeout = 5  # seconds; Chrome opens spare connections that send nothing, and one must not hold the window

    def do_GET(self) -> None:  # noqa: N802  (the name http.server calls)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        got = (query.get("state") or [""])[0]
        if not secrets.compare_digest(got.encode(), self.server.state.encode()) or not (
            "code" in query or "error" in query
        ):
            self.send_response(404)
            self.end_headers()
            return
        self.server.result = (query.get("code") or [""])[0] if "code" in query else None
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Done. You can close this window.")

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002  (the request line holds the code)
        return


def _wait_for_code(server: http.server.HTTPServer, seconds: float) -> str | None:
    """Serve one request at a time until the right one comes. Returns the code, or None."""
    server.result = ""
    deadline = time.monotonic() + seconds
    while server.result == "" and (left := deadline - time.monotonic()) > 0:
        server.timeout = left
        server.handle_request()
    return server.result or None


def _cmd_login(
    env_file: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    ask: Callable = input,
    ask_secret: Callable = getpass.getpass,
    open_url: Callable = webbrowser.open,
    wait: float = LOGIN_SECONDS,
) -> int:
    """Sign in once and append the three settings to env_file. Prints no secret. Returns the exit code."""
    old = env_file.read_text("utf-8-sig", errors="replace") if env_file.exists() else ""
    if any(_KEY.match(line) for line in old.splitlines()):
        print(f"{env_file} already has GOOGLE_CALENDAR_ settings; delete those lines first, nothing changed")
        return 1
    client_id = ask("Google OAuth client id (Desktop app): ").strip()
    client_secret = ask_secret("Google OAuth client secret: ").strip()
    if not (client_id and client_secret):
        print("both answers are needed; nothing saved")
        return 1
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    server = http.server.HTTPServer(("127.0.0.1", 0), _Callback)  # this computer only, one sign-in
    server.state = secrets.token_urlsafe(24)
    redirect = f"http://127.0.0.1:{server.server_port}"
    url = (
        AUTH_URL
        + "?"
        + urllib.parse.urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect,
                "response_type": "code",
                "scope": SCOPE,
                "state": server.state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "access_type": "offline",
                "prompt": "consent select_account",
            }
        )
    )
    print("Sign in with the Google account whose calendar Ahmad should read (it only learns free or busy).")
    print("If no browser opens, open this address in Chrome:\n" + url)
    try:
        open_url(url)
        code = _wait_for_code(server, wait)
    finally:
        server.server_close()
    if not code:
        print("no sign-in came back (cancelled or too slow); nothing saved")
        return 1

    async def exchange() -> str:
        async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport) as client:
            token = await _ask(
                client,
                TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": redirect,
                    "grant_type": "authorization_code",
                },
            )
        refresh = token.get("refresh_token")
        if not isinstance(refresh, str) or not refresh:
            raise Unreadable("Google sent no refresh token; remove Ahmad at myaccount.google.com/permissions")
        return refresh

    try:
        refresh = asyncio.run(exchange())
        free_or_busy = asyncio.run(_busy(client_id, client_secret, refresh, transport))  # proves it works
    except Unreadable as e:
        print(f"login failed: {e}")
        return 1
    except Exception as e:
        print(f"login failed: {type(e).__name__}")  # never str(e)
        return 1
    append_lines(
        env_file,
        [
            f"GOOGLE_CALENDAR_CLIENT_ID={client_id}",
            f"GOOGLE_CALENDAR_CLIENT_SECRET={client_secret}",
            f"GOOGLE_CALENDAR_REFRESH_TOKEN={refresh}",
        ],
    )
    print(f"the calendar answered: you are {'busy' if free_or_busy else 'free'} right now")
    print(f"saved 3 settings to {env_file}; now run ahmad-setup.ps1 import-env")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ahmad.core.freebusy", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="sign in to Google and save the calendar settings").add_argument(
        "--env-file", type=Path, default=DEFAULT_ENV
    )
    return _cmd_login(parser.parse_args(argv).env_file)


if __name__ == "__main__":
    raise SystemExit(main())
