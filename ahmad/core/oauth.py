"""Google's installed-app sign-in, shared by the calendar and the YouTube logins: PKCE (a one-time proof that
only this program holds) over a loopback address, so the code never leaves this computer. Every message that
comes out of here is a fixed short reason: never server text, a code or a token."""

from __future__ import annotations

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
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx

from ahmad.core.importenv import append_lines

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105  (an address)
TIMEOUT = 15.0  # seconds, for each request
LOGIN_SECONDS = 300  # how long the sign-in window waits for the owner


class Unreadable(Exception):
    """Google did not give a usable answer. The message is a fixed short reason, never server text."""


def secret(value: Any) -> str:
    return value.get_secret_value().strip() if value else ""


async def ask(client: httpx.AsyncClient, url: str, what: str = "Google", **kwargs: Any) -> dict:
    """One POST whose answer is a JSON object. Any other outcome is Unreadable, with a fixed reason."""
    try:
        r = await client.post(url, **kwargs)
    except httpx.HTTPError:  # its text can hold the address, so it is not kept
        raise Unreadable(f"{what} could not be reached") from None
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code in (400, 401, 403) and url == TOKEN_URL:
        raise Unreadable(f"Google refused the sign-in for {what}; run the login again")
    if r.status_code != 200 or not isinstance(body, dict):
        raise Unreadable(f"{what} did not answer")
    return body


async def access_token(
    client: httpx.AsyncClient, client_id: str, client_secret: str, refresh_token: str, what: str = "Google"
) -> str:
    """A short-lived access token from the saved refresh token."""
    token = await ask(
        client,
        TOKEN_URL,
        what,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
    )
    if not isinstance(token.get("access_token"), str):
        raise Unreadable(f"{what} did not answer")
    return token["access_token"]


class Callback(http.server.BaseHTTPRequestHandler):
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


def wait_for_code(server: http.server.HTTPServer, seconds: float) -> str | None:
    """Serve one request at a time until the right one comes. Returns the code, or None."""
    server.result = ""
    deadline = time.monotonic() + seconds
    while server.result == "" and (left := deadline - time.monotonic()) > 0:
        server.timeout = left
        server.handle_request()
    return server.result or None


def sign_in(
    client_id: str, scope: str, open_url: Callable, wait: float, hint: str
) -> tuple[str | None, str, str]:
    """Open the browser sign-in and wait for it. Returns (code or None, verifier, redirect address)."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    server = http.server.HTTPServer(("127.0.0.1", 0), Callback)  # this computer only, one sign-in
    server.state = secrets.token_urlsafe(24)
    redirect = f"http://127.0.0.1:{server.server_port}"
    query = {
        "client_id": client_id,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": scope,
        "state": server.state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent select_account",
    }
    url = AUTH_URL + "?" + urllib.parse.urlencode(query)
    print(hint)
    print("If no browser opens, open this address in Chrome:\n" + url)
    try:
        open_url(url)
        code = wait_for_code(server, wait)
    finally:
        server.server_close()
    return code, verifier, redirect


async def exchange(
    client_id: str,
    client_secret: str,
    code: str,
    verifier: str,
    redirect: str,
    what: str,
    transport: httpx.AsyncBaseTransport | None,
) -> str:
    """The refresh token for a sign-in code."""
    async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport) as client:
        token = await ask(
            client,
            TOKEN_URL,
            what,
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


def login(
    env_file: Path,
    *,
    prefix: str,
    scope: str,
    hint: str,
    what: str,
    verify: Callable[[str, str, str, httpx.AsyncBaseTransport | None], Awaitable[str]],
    transport: httpx.AsyncBaseTransport | None = None,
    ask: Callable = input,
    ask_secret: Callable = getpass.getpass,
    open_url: Callable = webbrowser.open,
    wait: float = LOGIN_SECONDS,
) -> int:
    """Sign in once and append PREFIX_CLIENT_ID, _CLIENT_SECRET and _REFRESH_TOKEN to env_file. `verify`
    proves the token works and returns one line to print. Prints no secret. Returns the exit code."""
    old = env_file.read_text("utf-8-sig", errors="replace") if env_file.exists() else ""
    key = re.compile(rf"\s*(?:export\s+)?{prefix}\w*\s*=\s*\S", re.IGNORECASE)  # a non-blank value
    if any(key.match(line) for line in old.splitlines()):
        print(f"{env_file} already has {prefix} settings; delete those lines first, nothing changed")
        return 1
    client_id = ask("Google OAuth client id (Desktop app): ").strip()
    client_secret = ask_secret("Google OAuth client secret: ").strip()
    if not (client_id and client_secret):
        print("both answers are needed; nothing saved")
        return 1
    code, verifier, redirect = sign_in(client_id, scope, open_url, wait, hint)
    if not code:
        print("no sign-in came back (cancelled or too slow); nothing saved")
        return 1
    try:
        refresh = asyncio.run(exchange(client_id, client_secret, code, verifier, redirect, what, transport))
        proof = asyncio.run(verify(client_id, client_secret, refresh, transport))  # proves it works
    except Unreadable as e:
        print(f"login failed: {e}")
        return 1
    except Exception as e:
        print(f"login failed: {type(e).__name__}")  # never str(e)
        return 1
    append_lines(
        env_file,
        [
            f"{prefix}CLIENT_ID={client_id}",
            f"{prefix}CLIENT_SECRET={client_secret}",
            f"{prefix}REFRESH_TOKEN={refresh}",
        ],
    )
    print(proof)
    print(f"saved 3 settings to {env_file}; now run ahmad-setup.ps1 import-env")
    return 0
