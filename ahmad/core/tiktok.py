"""Post one finished video to the owner's own TikTok account with the Content Posting API (Direct Post, file
upload). The only permission it asks for is `video.publish`. The refresh token is a key to that, so it never
goes into an error, a log or the audit log, and every message that comes out of here is a fixed short reason,
never server text. TikTok replaces the refresh token on every refresh, so the current one lives in core's
database (state key `tiktok.refresh`), and the one in ahmad.env is only where it starts.

An app that TikTok has not audited can only post privately (SELF_ONLY), so every post here is private.

The owner signs in once, in their own terminal:  python -m ahmad.core.tiktok login [--port N]
TikTok's desktop sign-in needs PKCE (a hex SHA-256 challenge) and a redirect address with a port that is
registered with the app: `http://127.0.0.1:*/callback/` (any port), or the exact port given with --port.

Read from TikTok's pages: the PKCE rules, the redirect rules, the token and account-check field names, the
chunk rules and the upload answers (206 until the last chunk, 201 for it).
UNVERIFIED (check these on the first real run):
- the names of the fields in the upload-start request (`disable_comment` and the like), and the error codes
  in REASONS that are not on the account-check page.
- the length of the video (90 seconds) is not checked here, only the size; the caller makes the file."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import http.server
import ipaddress
import re
import secrets
import sqlite3
import time
import urllib.parse
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ahmad.core import oauth, store
from ahmad.core.config import Settings
from ahmad.core.crosspost import MaybePosted
from ahmad.core.importenv import append_lines
from ahmad.core.oauth import Unreadable

SCOPE = "video.publish"
AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com"
TOKEN_URL = f"{API}/v2/oauth/token/"  # noqa: S105  (an address)
CREATOR_URL = f"{API}/v2/post/publish/creator_info/query/"
INIT_URL = f"{API}/v2/post/publish/video/init/"
STATUS_URL = f"{API}/v2/post/publish/status/fetch/"
DEFAULT_ENV = Path.home() / ".ahmad-staging" / "ahmad.env"
# Private to the owner. TikTok only lets an app it has not audited post like this. After TikTok audits the
# app, the owner changes this one word (and nothing else) to publish to everyone.
PRIVACY = "SELF_ONLY"
CAPTION_MAX = 2200
MAX_BYTES = 256 * 1024 * 1024  # a short video is a few megabytes; anything near this is not one of ours
# TikTok wants chunks of 5 to 64 MB (a file under 5 MB goes whole as one), lets the last chunk run to 128 MB,
# and wants a file over 64 MB in more than one chunk. The last chunk is always under twice the chunk size.
MAX_CHUNK = 64 * 1024 * 1024
# Once the last chunk is in, TikTok may post the video whatever happens next, so a later failure says this
# (core never retries it, because a retry could post the video twice).
MAYBE = "TikTok may already have it, so check the account"
# The upload address is only used when its host ends like this; it is checked before anything is sent to it.
UPLOAD_HOSTS = (".tiktokapis.com", ".tiktokcdn.com", ".tiktok.com")
SEND_TIMEOUT = 600.0  # one chunk
TRIES = 3
BACKOFF = 2.0  # seconds, doubled each try
RETRY = (500, 502, 503, 504)
POLL_EVERY = 5.0  # seconds between asking whether TikTok has finished
POLL_FOR = 300.0  # give up after about five minutes
STATE_REFRESH = "tiktok.refresh"  # the current refresh token, in core's database
STATE_BASE = "tiktok.refresh.base"  # a fingerprint of the ahmad.env token it replaced
JSON = "application/json; charset=UTF-8"
# What TikTok says when the account or the day's limit is the problem: fixed words, so a reader can act on
# it. Any other code gets the generic "refused" reason. All but the unaudited-app code are on TikTok's
# account-check page (they come back from that call); that one is UNVERIFIED.
REASONS = {
    "rate_limit_exceeded": "TikTok asked to slow down",
    "spam_risk_too_many_posts": "TikTok's limit on posts is reached for today",
    "unaudited_client_can_only_post_to_private_accounts": "TikTok allows only private accounts for this app",
    "scope_not_authorized": "TikTok refused the sign-in; run the login again",
    "access_token_invalid": "TikTok refused the sign-in; run the login again",
}
_KEYS = re.compile(r"\s*(?:export\s+)?TIKTOK_\w*\s*=\s*\S", re.IGNORECASE)  # a non-blank value


def configured(s: Settings) -> bool:
    return all(
        (
            s.tiktok_client_key.strip(),
            oauth.secret(s.tiktok_client_secret),
            oauth.secret(s.tiktok_refresh_token),
        )
    )


def caption(title: str, description: str) -> str:
    """Plain text: TikTok has one caption field, so the description follows the title. No angle brackets."""
    text = "\n\n".join(t for t in (title.strip(), description.strip()) if t)
    return re.sub(r"[<>]", "", text).strip()[:CAPTION_MAX]


def _chunks(size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count). The count rounds down, so the last chunk takes what is left over.
    A file over MAX_CHUNK is split in at least two, even when it is only a little over."""
    chunk = size if size <= MAX_CHUNK else min(MAX_CHUNK, size // 2)
    return chunk, size // chunk


def _upload_address(where: Any) -> str:
    """Where to send the file: a TikTok https address with a name (not a number) and no sign-in part."""
    parts = urllib.parse.urlsplit(where if isinstance(where, str) else "")
    host = parts.hostname or ""
    try:
        ipaddress.ip_address(host)
        is_number = True
    except ValueError:
        is_number = False
    if parts.scheme != "https" or is_number or parts.username is not None or not host.endswith(UPLOAD_HOSTS):
        raise Unreadable("TikTok did not give a usable upload address")
    return where


async def _ask(
    client: httpx.AsyncClient,
    url: str,
    step: str,
    *,
    token: str = "",
    headers: dict[str, str] | None = None,
    wrapped: bool = True,
    **kwargs: Any,
) -> dict:
    """One POST whose answer is a JSON object (the part under "data" unless the answer is not wrapped).
    A network error or a 5xx is tried again; any other failure is Unreadable (fixed words). The calls made
    with a token are the API calls, which send JSON; the token call sends a form."""
    api = {"Content-Type": JSON, "Authorization": f"Bearer {token}"} if token else {}
    sent = {**(headers or {}), **api}
    r = None
    for attempt in range(TRIES):
        if attempt:
            await asyncio.sleep(BACKOFF * 2 ** (attempt - 1))
        try:
            r = await client.post(url, headers=sent, **kwargs)
        except httpx.HTTPError:  # its text can hold the address, so it is not kept
            r = None
            continue
        if r.status_code not in RETRY:
            break
    if r is None:
        raise Unreadable("TikTok could not be reached")
    if r.status_code in RETRY:
        raise Unreadable("TikTok did not answer")
    try:
        body = r.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise Unreadable("TikTok did not answer")
    err = body.get("error")  # {"code": "ok", ...} on the API calls, a plain word on the token call
    code = err.get("code") if isinstance(err, dict) else err
    code = code if isinstance(code, str) else None
    if r.status_code != 200 or code not in (None, "ok"):
        hint = "; run the login again" if step == "sign-in" else ""
        raise Unreadable(REASONS.get(code or "") or f"TikTok refused the {step} (HTTP {r.status_code}){hint}")
    data = body.get("data") if wrapped else body
    if not isinstance(data, dict):
        raise Unreadable("TikTok did not answer")
    return data


def _refresh_token(s: Settings, conn: sqlite3.Connection) -> tuple[str, str]:
    """(the refresh token to use, a fingerprint of the one in the settings). The stored one wins, unless the
    settings were changed since it was stored (the owner signed in again): then the new login wins."""
    given = oauth.secret(s.tiktok_refresh_token)
    mark = hashlib.sha256(given.encode()).hexdigest()
    stored = store.get_state(conn, STATE_REFRESH).strip()
    return (stored if stored and store.get_state(conn, STATE_BASE) == mark else given), mark


def _save_refresh(conn: sqlite3.Connection, token: str, mark: str) -> None:
    """Both state keys in one transaction: the token and the fingerprint it belongs to are never split."""
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            store.set_state(conn, STATE_REFRESH, token)
            store.set_state(conn, STATE_BASE, mark)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    except sqlite3.Error:  # the new token is lost, so posting on would leave the next run with a dead one
        raise Unreadable("TikTok sign-in could not be saved, so log in again") from None


async def _access(s: Settings, conn: sqlite3.Connection, client: httpx.AsyncClient) -> str:
    """A short-lived access token (two hours). TikTok hands out a new refresh token with it, and that one is
    saved before anything else happens, because the old one may stop working."""
    use, mark = _refresh_token(s, conn)
    body = await _ask(
        client,
        TOKEN_URL,
        "sign-in",
        wrapped=False,
        data={
            "client_key": s.tiktok_client_key.strip(),
            "client_secret": oauth.secret(s.tiktok_client_secret),
            "grant_type": "refresh_token",
            "refresh_token": use,
        },
    )
    new = body.get("refresh_token")
    if isinstance(new, str) and new.strip():
        # saved before anything else, even before the access token is checked
        _save_refresh(conn, new.strip(), mark)
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        raise Unreadable("TikTok did not answer")
    return token


async def _send(client: httpx.AsyncClient, where: str, path: Path, size: int, chunk: int, total: int) -> bool:
    """Send the file chunk by chunk. False means the upload address had expired (the caller starts over once).
    No Authorization header goes with the chunks: the address itself is the permission. From the moment the
    last chunk is taken (201), anything unclear raises MaybePosted, because TikTok may post the video."""
    with path.open("rb") as f:
        for n in range(total):
            final = n == total - 1
            first = n * chunk
            last = size - 1 if final else first + chunk - 1
            f.seek(first)
            data = f.read(last - first + 1)
            headers = {
                "Content-Type": "video/mp4",
                "Content-Length": str(len(data)),
                "Content-Range": f"bytes {first}-{last}/{size}",
            }
            want = 201 if final else 206  # 206: more to come; 201: finished (TikTok documents no other 2xx)
            for attempt in range(TRIES):
                if attempt:
                    await asyncio.sleep(BACKOFF * 2 ** (attempt - 1))
                try:
                    r = await client.put(where, content=data, headers=headers, timeout=SEND_TIMEOUT)
                except httpx.HTTPError:
                    continue
                if r.status_code == want:
                    break
                # A later try only follows a lost reply or a 5xx, so an earlier try of the last chunk may have
                # been taken: any answer that ends the loop (a 403, a 416, another 4xx) is then unclear.
                if final and attempt and r.status_code not in RETRY:
                    raise MaybePosted(MAYBE)
                if r.status_code == 403:
                    return False
                if 200 <= r.status_code < 300:  # not an answer TikTok documents, so what it did is unknown
                    raise MaybePosted(MAYBE)
                if r.status_code not in RETRY:  # a 4xx will not get better by trying again
                    raise Unreadable(f"TikTok did not take the video (HTTP {r.status_code})")
            else:
                if final:  # an earlier try may have been taken with its reply lost
                    raise MaybePosted(MAYBE)
                raise Unreadable("TikTok did not take the whole video")
    return True


async def _wait(client: httpx.AsyncClient, token: str, publish_id: str) -> None:
    """The whole video is in, so only an explicit FAILED (TikTok says it did not post) can be tried again;
    any other trouble (no answer, a 429, a refusal, too slow) is MaybePosted."""
    deadline = time.monotonic() + POLL_FOR
    while True:
        try:
            data = await _ask(
                client, STATUS_URL, "status check", token=token, json={"publish_id": publish_id}
            )
        except Unreadable:
            raise MaybePosted(MAYBE) from None
        status = data.get("status")
        if status == "PUBLISH_COMPLETE":
            return
        if status == "FAILED":
            raise Unreadable("TikTok refused the video")
        if time.monotonic() >= deadline:
            raise MaybePosted(MAYBE)
        await asyncio.sleep(POLL_EVERY)


async def post(
    s: Settings,
    conn: sqlite3.Connection,
    path: Path,
    title: str,
    description: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Post the file as a new private video and return the publish id. Raises Unreadable (fixed reason), or
    MaybePosted when the failure came after the last chunk was taken."""
    size = path.stat().st_size
    if not 0 < size <= MAX_BYTES:
        raise Unreadable("the video file is empty or too big")
    chunk, total = _chunks(size)
    async with httpx.AsyncClient(timeout=oauth.TIMEOUT, transport=transport) as client:
        token = await _access(s, conn, client)
        creator = await _ask(client, CREATOR_URL, "account check", token=token)
        options = creator.get("privacy_level_options")
        if not isinstance(options, list) or PRIVACY not in options:
            raise Unreadable("TikTok will not take a private post from this account")
        body = {
            "post_info": {
                "title": caption(title, description) or "Video",
                "privacy_level": PRIVACY,
                # an interaction the account has switched off stays off; the field names are UNVERIFIED
                "disable_comment": bool(creator.get("comment_disabled")),
                "disable_duet": bool(creator.get("duet_disabled")),
                "disable_stitch": bool(creator.get("stitch_disabled")),
                "brand_content_toggle": False,
                "brand_organic_toggle": False,
                "is_aigc": True,  # the pictures and the voice are made by AI, and it says so
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk,
                "total_chunk_count": total,
            },
        }
        for _ in range(2):  # the second go is only for an upload address that had expired
            started = await _ask(client, INIT_URL, "upload start", token=token, json=body)
            publish_id = started.get("publish_id")
            where = _upload_address(started.get("upload_url"))
            if not isinstance(publish_id, str) or not publish_id:
                raise Unreadable("TikTok did not say which post it made")
            if await _send(client, where, path, size, chunk, total):
                break
        else:
            raise Unreadable("TikTok's upload address expired twice")
        await _wait(client, token, publish_id)
    return publish_id


def _sign_in(client_key: str, port: int, open_url: Callable, wait: float) -> tuple[str | None, str, str]:
    """Open the browser sign-in and wait for it. Returns (code or None, PKCE verifier, redirect address).
    TikTok's desktop sign-in needs PKCE. The verifier is 86 characters from A-Z a-z 0-9 - _ (TikTok allows 43
    to 128 of those plus . and ~) and the challenge is its SHA-256 in HEX, not base64url like Google's."""
    verifier = secrets.token_urlsafe(64)
    server = http.server.HTTPServer(("127.0.0.1", port), oauth.Callback)  # this computer only, one sign-in
    server.state = secrets.token_urlsafe(24)
    redirect = f"http://127.0.0.1:{server.server_port}/callback/"  # TikTok wants a port, and the app's list
    query = {
        "client_key": client_key,
        "scope": SCOPE,
        "response_type": "code",
        "redirect_uri": redirect,
        "state": server.state,
        "code_challenge": hashlib.sha256(verifier.encode()).hexdigest(),
        "code_challenge_method": "S256",
    }
    url = AUTH_URL + "?" + urllib.parse.urlencode(query)
    print("Sign in with the TikTok account Ahmad should post to. Ahmad may only post videos.")
    print("If no browser opens, open this address in Chrome:\n" + url)
    try:
        open_url(url)
        code = oauth.wait_for_code(server, wait)
    finally:
        server.server_close()
    return code, verifier, redirect


async def _exchange(
    client_key: str,
    client_secret: str,
    code: str,
    verifier: str,
    redirect: str,
    transport: httpx.AsyncBaseTransport | None,
) -> str:
    """The refresh token for a sign-in code."""
    async with httpx.AsyncClient(timeout=oauth.TIMEOUT, transport=transport) as client:
        body = await _ask(
            client,
            TOKEN_URL,
            "sign-in",
            wrapped=False,
            data={
                "client_key": client_key,
                "client_secret": client_secret,
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": redirect,
            },
        )
    refresh = body.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise Unreadable("TikTok sent no refresh token")
    return refresh


def _cmd_login(
    env_file: Path,
    *,
    port: int = 0,
    transport: httpx.AsyncBaseTransport | None = None,
    ask: Callable = input,
    ask_secret: Callable = getpass.getpass,
    open_url: Callable = webbrowser.open,
    wait: float = oauth.LOGIN_SECONDS,
) -> int:
    """Sign in once and append TIKTOK_CLIENT_KEY, _CLIENT_SECRET and _REFRESH_TOKEN to env_file. Prints no
    secret. Returns the exit code."""
    old = env_file.read_text("utf-8-sig", errors="replace") if env_file.exists() else ""
    if any(_KEYS.match(line) for line in old.splitlines()):
        print(f"{env_file} already has TIKTOK_ settings; delete those lines first, nothing changed")
        return 1
    client_key = ask("TikTok client key: ").strip()
    client_secret = ask_secret("TikTok client secret: ").strip()
    if not (client_key and client_secret):
        print("both answers are needed; nothing saved")
        return 1
    try:
        code, verifier, redirect = _sign_in(client_key, port, open_url, wait)
        if not code:
            print("no sign-in came back (cancelled or too slow); nothing saved")
            return 1
        refresh = asyncio.run(_exchange(client_key, client_secret, code, verifier, redirect, transport))
    except Unreadable as e:
        print(f"login failed: {e}")
        return 1
    except Exception as e:
        print(f"login failed: {type(e).__name__}")  # never str(e)
        return 1
    append_lines(  # the secret and the token go in as plain text, like ahmad/core/oauth.py does for Google
        env_file,
        [
            f"TIKTOK_CLIENT_KEY={client_key}",
            f"TIKTOK_CLIENT_SECRET={client_secret}",
            f"TIKTOK_REFRESH_TOKEN={refresh}",
        ],
    )
    print(f"saved 3 settings to {env_file}; now run ahmad-setup.ps1 import-env")
    print("Posts stay private (only you can see them) until TikTok has audited the app.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ahmad.core.tiktok", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    login = sub.add_parser("login", help="sign in to TikTok and save the TikTok settings")
    login.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    login.add_argument(
        "--port",
        type=int,
        default=0,
        help="listen on this port; TikTok needs http://127.0.0.1:PORT/callback/ (PORT may be *) registered",
    )
    args = parser.parse_args(argv)
    return _cmd_login(args.env_file, port=args.port)


if __name__ == "__main__":
    raise SystemExit(main())
