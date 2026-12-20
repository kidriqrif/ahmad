"""Post one finished video as a Facebook Page Reel and as an Instagram Reel through Meta's Graph API, by
uploading the file itself (no public address needed). The Page access token is a key to the owner's page, so
it never goes into an error, a log or the audit log, only to a Facebook address, and every message that comes
out of here is a fixed short reason, never server text, an id or an address.

The owner signs in once, in their own terminal:  python -m ahmad.core.meta login"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import re
import sqlite3
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx

from ahmad.core import oauth
from ahmad.core.config import Settings
from ahmad.core.crosspost import MaybePosted
from ahmad.core.importenv import append_lines
from ahmad.core.oauth import Unreadable

# Some requests carry the access token in the query string, and httpx logs the address at INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)

# v27.0 is the newest version in Meta's changelog (introduced 2026-11-04; its versions page still listed
# v26.0 as newest when this was checked). Change it here, nowhere else.
GRAPH = "https://graph.facebook.com/v27.0"
RUPLOAD = "https://rupload.facebook.com"
VERSION = GRAPH.rsplit("/", 1)[1]
DEFAULT_ENV = Path.home() / ".ahmad-staging" / "ahmad.env"
SCOPES = (
    "pages_show_list, pages_read_engagement, pages_manage_posts, instagram_basic, instagram_content_publish"
)
MAX_BYTES = 256 * 1024 * 1024  # a short video is a few megabytes; anything near this is not one of ours
LIMIT = 2000  # characters in a caption
LABEL = "Made with AI"
START_TIMEOUT = 30.0
SEND_TIMEOUT = 600.0  # one go at the whole file
FINISH_TIMEOUT = 120.0  # the finish and publish calls: Meta can be slow to answer them
CHUNK = 1024 * 1024  # the file goes out this many bytes at a time
TRIES = 3
BACKOFF = 2.0  # seconds, doubled each try
POLL_SECONDS = 20.0  # between two looks at how far Facebook or Instagram got
POLL_TRIES = 15  # about five minutes in all
FACEBOOK_MAYBE = "Facebook may already have it, so check the page"
INSTAGRAM_MAYBE = "Instagram may already have it, so check the account"
RATE = "Meta says too many requests, try later"
PERMISSION = "Meta refused the permission, so log in again"
# Meta's error.code numbers (from its error reference, not re-checked for this version). 190 is handled apart.
CODES = {4: RATE, 17: RATE, 32: RATE, 613: RATE, 10: PERMISSION, **dict.fromkeys(range(200, 300), PERMISSION)}
FAILED = ("upload_failed", "expired", "error")  # Facebook video_status values that mean it will not publish
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_WORD = re.compile(r"\S{1,2000}")  # a token or secret: no spaces, and no line break that could add env lines


def facebook_configured(s: Settings) -> bool:
    return bool(s.meta_page_id.strip() and oauth.secret(s.meta_page_token))


# A Facebook-only login writes this as the Instagram id: import-env never clears a key and ignores empty
# values, so a plain omission would leave an older Instagram id in core's settings.
NO_INSTAGRAM = "none"


def instagram_configured(s: Settings) -> bool:
    ig = s.meta_instagram_id.strip()
    return bool(ig and ig != NO_INSTAGRAM and oauth.secret(s.meta_page_token))


def caption(text: str, limit: int = LIMIT) -> str:
    """Plain text only (angle brackets dropped), cut to the limit, and the AI label never cut off."""
    text = re.sub(r"[<>]", "", text).strip()
    cut = text[:limit]
    if LABEL in text and LABEL not in cut:
        cut = text[: limit - len(LABEL) - 2].rstrip() + "\n\n" + LABEL
    return cut


def _why(what: str, r: httpx.Response, body: Any) -> str:
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    # 190 is Meta's code for an expired or invalid token (from its error list, not checked for this version)
    if code == 190:
        return f"{what} refused the access token; run the login again"
    if isinstance(code, int) and code in CODES:  # never Meta's own message text
        return CODES[code]
    if r.status_code == 200:
        return f"{what} gave an answer that could not be read"
    return f"{what} did not accept the request (HTTP {r.status_code})"


def _fail(maybe: str | None, why: str) -> Unreadable:
    """MaybePosted, with its fixed reason, when the post may be up already; else a plain Unreadable."""
    return MaybePosted(maybe) if maybe else Unreadable(why)


async def _call(
    client: httpx.AsyncClient,
    what: str,
    method: str,
    url: str,
    *,
    retry: bool = False,
    maybe: str | None = None,
    **kwargs: Any,
) -> dict:
    """One request whose answer is a JSON object. Only a step that is safe to repeat (`retry`) is tried again,
    and only after a network failure or a 5xx. Any other outcome is Unreadable, with a fixed reason.
    `maybe` marks the step that publishes: once it was sent, any failure except a clear refusal (a 4xx with
    a JSON `error`) is MaybePosted with that reason, because core must not post the video a second time.
    Redirects are not followed, so the token cannot be passed on to another address. A GET carries the token
    in its query string (Meta's documented way); httpx logs that address at INFO, so the logger is held at
    WARNING above."""
    tries = TRIES if retry else 1
    for attempt in range(tries):
        try:
            r = await client.request(method, url, **kwargs)
        except httpx.HTTPError:  # its text can hold the address, so it is not kept
            r = None
        if r is not None and r.status_code < 500:
            break  # a 4xx will not get better by trying again
        if attempt + 1 < tries:
            await asyncio.sleep(BACKOFF * 2**attempt)
    if r is None:
        raise _fail(maybe, f"{what} could not be reached")
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code != 200 or not isinstance(body, dict):
        refused = (
            400 <= r.status_code < 500 and isinstance(body, dict) and isinstance(body.get("error"), dict)
        )
        raise _fail(None if refused else maybe, _why(what, r, body))
    return body


def _id(what: str, value: Any, noun: str, maybe: str | None = None) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise _fail(maybe, f"{what} gave no usable {noun} id")
    return value


def _address(what: str, given: Any, fallback: str) -> str:
    """Where to send the file: the address Meta gave, if it is a Facebook one, else the documented one. The
    token goes there too, so anything that is not https on a facebook.com host is refused."""
    if given is None:
        return fallback
    try:
        url = httpx.URL(given)  # the same parser that sends the request, so the two cannot disagree
        usable = url.scheme == "https" and url.host.endswith(".facebook.com")
    except (httpx.InvalidURL, TypeError):
        usable = False
    if not usable:
        raise Unreadable(f"{what} did not give a usable upload address")
    return given


def _file(path: Path) -> int:
    """The size of the file, if it is a size we send."""
    size = path.stat().st_size
    if not 0 < size <= MAX_BYTES:
        raise Unreadable("the video file is empty or too big")
    return size


class _Chunks:
    """The file as an async iterable, CHUNK bytes at a time, so it is never held in memory. Each pass opens
    the file again and starts at the beginning, so a retried upload sends the whole file again."""

    def __init__(self, path: Path) -> None:
        self.path = path

    async def __aiter__(self) -> AsyncIterator[bytes]:
        with self.path.open("rb") as f:
            while chunk := f.read(CHUNK):
                yield chunk


async def _send(client: httpx.AsyncClient, what: str, where: str, token: str, path: Path, size: int) -> dict:
    """The file bytes in one go. Starting again at offset 0 is safe, so this step is tried again."""
    return await _call(
        client,
        what,
        "POST",
        where,
        retry=True,
        content=_Chunks(path),
        headers={
            "Authorization": f"OAuth {token}",
            "offset": "0",
            "file_size": str(size),
            "Content-Length": str(size),  # explicit, so httpx does not fall back to chunked encoding
        },
        timeout=SEND_TIMEOUT,
    )


async def _published(client: httpx.AsyncClient, what: str, video: str, token: str) -> None:
    """After the finish call: look at Facebook's status until it says the video is published. A look that
    fails or has a shape we do not know counts as "still processing", never as success. A definite error
    state is a plain Unreadable (Facebook says it did not publish, so doing it all again is safe). Running
    out of tries is MaybePosted: it may still go up."""
    for _ in range(POLL_TRIES):
        try:
            look = await _call(
                client,
                what,
                "GET",
                f"{GRAPH}/{video}",
                retry=True,
                params={"fields": "status", "access_token": token},
            )
        except Unreadable:
            look = {}
        state = look.get("status") if isinstance(look.get("status"), dict) else {}
        phase = state.get("publishing_phase")
        publish = phase.get("publish_status") if isinstance(phase, dict) else None
        if publish == "published":
            return
        if state.get("video_status") in FAILED or publish == "error":
            raise Unreadable("Facebook rejected the video")
        await asyncio.sleep(POLL_SECONDS)
    raise MaybePosted(FACEBOOK_MAYBE)


async def post_facebook(
    s: Settings,
    conn: sqlite3.Connection,
    path: Path,
    title: str,
    description: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Post the file as a Page Reel and return its video id. `conn` is not used; it keeps the signature
    the same as post_instagram. Raises Unreadable, with a fixed reason; MaybePosted (a kind of Unreadable)
    once the finish call was sent and the video may be up."""
    what = "Facebook"
    size = _file(path)
    page, token = s.meta_page_id.strip(), oauth.secret(s.meta_page_token)
    reels = f"{GRAPH}/{page}/video_reels"
    async with httpx.AsyncClient(timeout=START_TIMEOUT, transport=transport) as client:
        started = await _call(
            client, what, "POST", reels, data={"upload_phase": "start", "access_token": token}
        )
        video = _id(what, started.get("video_id"), "video")
        where = _address(what, started.get("upload_url"), f"{RUPLOAD}/video-upload/{VERSION}/{video}")
        sent = await _send(client, what, where, token, path, size)
        if sent.get("success") is not True:
            raise Unreadable(f"{what} did not take the video")
        # This look before the finish is optional, so a failed look is ignored.
        try:
            look = await _call(
                client,
                what,
                "GET",
                f"{GRAPH}/{video}",
                retry=True,
                params={"fields": "status", "access_token": token},
            )
        except Unreadable:
            look = {}
        if isinstance(look.get("status"), dict) and look["status"].get("video_status") == "error":
            raise Unreadable("Facebook refused the video")
        finish = {
            "upload_phase": "finish",
            "video_id": video,
            "video_state": "PUBLISHED",
            "description": caption(description),
            "is_ai_generated": "true",
            "access_token": token,
        }
        if title := re.sub(r"[<>]", "", title).strip()[:100]:  # Meta's title limit is unchecked
            finish["title"] = title
        done = await _call(  # not repeated: it could post twice
            client, what, "POST", reels, data=finish, timeout=FINISH_TIMEOUT, maybe=FACEBOOK_MAYBE
        )
        if (
            "success" in done and done["success"] is not True
        ):  # whether this answer has "success" is unverified
            raise MaybePosted(FACEBOOK_MAYBE)
        await _published(client, what, video, token)
    return video  # unverified: whether the finish answer has a separate post id


async def _start_instagram(
    client: httpx.AsyncClient, ig: str, token: str, text: str, container_url: str
) -> tuple[str, str]:
    """Make the upload container and say where its bytes go: (container id, upload address).
    UNVERIFIED: the docs say resumable upload is only for apps with Facebook Login for Business and the
    exact session-start call was garbled when read. Check this and _send against Meta's endpoint reference
    on the first real post. It uses the `uri` the answer carries if there is one, else the rupload address."""
    what = "Instagram"
    made = await _call(
        client,
        what,
        "POST",
        container_url,
        data={"media_type": "REELS", "upload_type": "resumable", "caption": text, "access_token": token},
    )
    container = _id(what, made.get("id"), "reel")
    return container, _address(what, made.get("uri"), f"{RUPLOAD}/ig-api-upload/{VERSION}/{container}")


async def post_instagram(
    s: Settings,
    conn: sqlite3.Connection,
    path: Path,
    title: str,
    description: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Post the file as an Instagram Reel and return its media id. `conn` and `title` are not used (a reel
    has only a caption); they keep the signature the same as post_facebook. Raises Unreadable; MaybePosted
    (a kind of Unreadable) once the publish call was sent and the reel may be up."""
    what = "Instagram"
    size = _file(path)
    ig, token = s.meta_instagram_id.strip(), oauth.secret(s.meta_page_token)
    async with httpx.AsyncClient(timeout=START_TIMEOUT, transport=transport) as client:
        container, where = await _start_instagram(
            client, ig, token, caption(description), f"{GRAPH}/{ig}/media"
        )
        await _send(
            client, what, where, token, path, size
        )  # unverified: the answer is not checked, the poll decides
        for _ in range(POLL_TRIES):
            look = await _call(
                client,
                what,
                "GET",
                f"{GRAPH}/{container}",
                retry=True,
                params={"fields": "status_code", "access_token": token},
            )
            if look.get("status_code") == "FINISHED":
                break
            if look.get("status_code") in ("ERROR", "EXPIRED"):
                raise Unreadable("Instagram refused the video")
            await asyncio.sleep(POLL_SECONDS)
        else:
            raise Unreadable("Instagram took too long to process the video")
        made = await _call(  # not repeated: a second one could post twice
            client,
            what,
            "POST",
            f"{GRAPH}/{ig}/media_publish",
            data={"creation_id": container, "access_token": token},
            timeout=FINISH_TIMEOUT,
            maybe=INSTAGRAM_MAYBE,
        )
    return _id(what, made.get("id"), "reel", INSTAGRAM_MAYBE)


async def _find(
    app_id: str, app_secret: str, short: str, transport: httpx.AsyncBaseTransport | None, ask: Callable
):
    """From a short-lived user token to (page id, page token, Instagram id). The Instagram id is empty when
    the Page has no linked Instagram account. With more than one Page, the owner is asked which one (`ask`).
    Raises Unreadable."""
    what = "Meta"
    async with httpx.AsyncClient(timeout=oauth.TIMEOUT, transport=transport) as client:
        long_lived = await _call(
            client,
            what,
            "GET",
            f"{GRAPH}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": app_id,
                "client_secret": app_secret,
                "fb_exchange_token": short,
            },
        )
        user = long_lived.get("access_token")
        if not isinstance(user, str) or not _WORD.fullmatch(user):
            raise Unreadable("Meta did not give a long-lived token")
        pages = (await _call(client, what, "GET", f"{GRAPH}/me/accounts", params={"access_token": user})).get(
            "data"
        )
        pages = (
            [
                p
                for p in pages
                if isinstance(p, dict) and isinstance(p.get("id"), str) and _ID.fullmatch(p["id"])
            ]
            if isinstance(pages, list)
            else []
        )
        if not pages:
            raise Unreadable("Meta lists no Facebook page for this login")
        page = pages[0]
        if len(pages) > 1:  # a Page's id and name are not secrets
            print("This login manages several Facebook pages:")
            for p in pages:
                print(f"  {p['id']}  {''.join(c for c in str(p.get('name', '')) if c.isprintable())[:60]}")
            wanted = ask("Id of the page to use: ").strip()
            page = next((p for p in pages if p["id"] == wanted), None)
            if page is None:
                raise Unreadable("that id is not one of the listed pages")
        page_id = page["id"]
        # A Page token made from a long-lived user token is believed never to expire. Unverified.
        page_token = page.get("access_token")
        if not isinstance(page_token, str) or not _WORD.fullmatch(page_token):
            raise Unreadable("Meta did not give a page token")
        found = await _call(
            client,
            what,
            "GET",
            f"{GRAPH}/{page_id}",
            params={"fields": "instagram_business_account", "access_token": page_token},
        )
    account = found.get("instagram_business_account")
    if not isinstance(account, dict):  # Facebook alone is a valid setup
        return page_id, page_token, ""
    return page_id, page_token, _id(what, account.get("id"), "account")


def _cmd_login(
    env_file: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    ask: Callable = input,
    ask_secret: Callable = getpass.getpass,
) -> int:
    """Sign in once and append the four META_ settings to env_file (the Instagram id is NO_INSTAGRAM when the
    Page has no Instagram account). Prints no secret. Returns an exit code."""
    old = env_file.read_text("utf-8-sig", errors="replace") if env_file.exists() else ""
    key = re.compile(r"\s*(?:export\s+)?META_\w*\s*=\s*\S", re.IGNORECASE)  # a non-blank value
    if any(key.match(line) for line in old.splitlines()):
        print(f"{env_file} already has META_ settings; delete those lines first, nothing changed")
        return 1
    print(
        "In Meta's Graph API Explorer, pick your app, ask for these permissions and copy the access token:\n"
        + SCOPES
    )
    app_id = ask("Meta app id: ").strip()
    app_secret = ask_secret("Meta app secret (used for this login only, not saved): ").strip()
    short = ask_secret("Short-lived user access token: ").strip()
    if not all(_WORD.fullmatch(x) for x in (app_id, app_secret, short)):
        print("all three answers are needed, without spaces; nothing saved")
        return 1
    try:
        page_id, page_token, ig = asyncio.run(_find(app_id, app_secret, short, transport, ask))
    except Unreadable as e:
        print(f"login failed: {e}")
        return 1
    except Exception as e:
        print(f"login failed: {type(e).__name__}")  # never str(e)
        return 1
    lines = [
        f"META_APP_ID={app_id}",
        f"META_PAGE_ID={page_id}",
        f"META_PAGE_TOKEN={page_token}",
        f"META_INSTAGRAM_ID={ig or NO_INSTAGRAM}",
    ]
    append_lines(env_file, lines)
    print(
        "Facebook page and Instagram account found."
        if ig
        else "Facebook page found. Instagram stays off because no Instagram account is linked to that Page."
    )
    print(f"saved {len(lines)} settings to {env_file}; now run ahmad-setup.ps1 import-env")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ahmad.core.meta", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="log in to Meta and save the Facebook and Instagram settings").add_argument(
        "--env-file", type=Path, default=DEFAULT_ENV
    )
    return _cmd_login(parser.parse_args(argv).env_file)


if __name__ == "__main__":
    raise SystemExit(main())
