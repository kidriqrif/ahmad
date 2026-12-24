"""Upload one finished video to the owner's YouTube channel, and read how a video did (spec/SPEC-uploads.md,
section 7). It asks for two permissions: `youtube.upload` (add a video) and `youtube.readonly` (see the
account's YouTube data). It can never change or delete anything. The refresh token is a key to that, so it
never goes into an error, a log or the audit log, and every message that comes out of here is a fixed short
reason, never server text.

The owner signs in once, in their own terminal:  python -m ahmad.core.youtube login"""

from __future__ import annotations

import argparse
import asyncio
import re
import urllib.parse
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from ahmad.core import oauth
from ahmad.core.config import Settings
from ahmad.core.crosspost import MaybePosted
from ahmad.core.importenv import STAGING
from ahmad.core.oauth import Unreadable

SCOPE = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
RESULTS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
START_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
WHAT = "YouTube"
PRIVACIES = ("private", "unlisted", "public")
MAX_BYTES = 256 * 1024 * 1024  # a short video is a few megabytes; anything near this is not one of ours
START_TIMEOUT = 30.0
SEND_TIMEOUT = 600.0  # one go at the whole file
TRIES = 3
BACKOFF = 2.0  # seconds, doubled each try
CATEGORY = "22"  # People & Blogs
_ID = re.compile(r"[A-Za-z0-9_-]{6,32}")
MAYBE = "YouTube may already have it, so check the channel"
# what YouTube says when the channel or the day's quota is the problem: fixed words, so a reader can act on it
REASONS = {
    "youtubeSignupRequired": "this Google account has no YouTube channel yet; create one first",
    "quotaExceeded": "YouTube's limit is reached for today",
    "uploadLimitExceeded": "YouTube's upload limit is reached for now",
    "rateLimitExceeded": "YouTube asked to slow down",
    "insufficientPermissions": "YouTube refused the sign-in; run the login again",
    "forbidden": "YouTube refused the upload for this account",
    "invalidMetadata": "YouTube refused the title or description",
}


class NotAllowed(Unreadable):
    """YouTube does not let this sign-in read the numbers. An upload can still work."""


def _values(s: Settings) -> tuple[str, str, str]:
    return (
        s.youtube_client_id.strip(),
        oauth.secret(s.youtube_client_secret),
        oauth.secret(s.youtube_refresh_token),
    )


def configured(s: Settings) -> bool:
    return all(_values(s))


def privacy(s: Settings) -> str:
    """What the owner asked for; anything that is not one of the three words is the safe one."""
    value = s.youtube_privacy.strip().lower()
    return value if value in PRIVACIES else "private"


def clean(text: str, limit: int) -> str:
    """YouTube refuses angle brackets in a title or description, and the limits count characters."""
    return re.sub(r"[<>]", "", text).strip()[:limit]


def _why(r: httpx.Response) -> str:
    try:
        reason = r.json()["error"]["errors"][0]["reason"]
    except (ValueError, KeyError, IndexError, TypeError):
        reason = None
    if reason in REASONS:
        return REASONS[reason]
    return f"YouTube refused the upload (HTTP {r.status_code})"


def _session_address(r: httpx.Response) -> str:
    """Where to send the file. It must be a Google address, because the token goes there too."""
    where = r.headers.get("Location", "")
    parts = urllib.parse.urlsplit(where)
    if parts.scheme != "https" or not (parts.hostname or "").endswith(".googleapis.com"):
        raise Unreadable("YouTube did not give a usable upload address")
    return where


def _done(r: httpx.Response) -> str:
    try:
        video = r.json()["id"]
    except (ValueError, KeyError, TypeError):
        video = None
    if not isinstance(video, str) or not _ID.fullmatch(video):
        raise MaybePosted(MAYBE)
    return video


async def _resume_point(client: httpx.AsyncClient, where: str, headers: dict, size: int) -> int | str | None:
    """How many bytes YouTube already has (an int), the video id if it already finished, or None if the
    answer does not show that any of the file is still missing."""
    try:
        r = await client.put(where, headers={**headers, "Content-Range": f"bytes */{size}"}, content=b"")
    except httpx.HTTPError:
        return None
    if r.status_code in (200, 201):
        return _done(r)
    if r.status_code != 308:
        return None
    seen = re.fullmatch(r"bytes=0-(\d+)", r.headers.get("Range", ""))
    have = int(seen.group(1)) + 1 if seen else 0
    return have if have < size else None


async def upload(
    s: Settings,
    path: Path,
    title: str,
    description: str,
    tags: Sequence[str] = (),
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Upload the file as a new video and return its id. Raises Unreadable, with a fixed reason, or
    MaybePosted (a kind of Unreadable) when YouTube may have the whole file, so it must not be sent again."""
    size = path.stat().st_size
    if not 0 < size <= MAX_BYTES:
        raise Unreadable("the video file is empty or too big")
    kept: list[str] = []
    for tag in tags:  # at most 500 characters of tags in all
        if (tag := clean(tag, 40)) and sum(len(t) + 1 for t in kept) + len(tag) < 480:
            kept.append(tag)
    body: dict[str, Any] = {
        "snippet": {
            "title": clean(title, 100) or "Video",
            "description": clean(description, 5000),
            "tags": kept,
            "categoryId": CATEGORY,
        },
        "status": {
            "privacyStatus": privacy(s),
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,  # the pictures and the voice are made by AI, and it says so
        },
    }
    client_id, client_secret, refresh = _values(s)
    data = path.read_bytes()
    async with httpx.AsyncClient(timeout=START_TIMEOUT, transport=transport) as client:
        token = await oauth.access_token(client, client_id, client_secret, refresh, WHAT)
        headers = {"Authorization": f"Bearer {token}"}
        try:
            r = await client.post(
                START_URL,
                json=body,
                headers={
                    **headers,
                    "X-Upload-Content-Length": str(size),
                    "X-Upload-Content-Type": "video/mp4",
                },
            )
        except httpx.HTTPError:  # its text can hold the address, so it is not kept
            raise Unreadable("YouTube could not be reached") from None
        if r.status_code != 200:
            raise Unreadable(_why(r))
        where = _session_address(r)
        start = 0
        maybe = False  # the last byte may have arrived and nothing has shown otherwise
        for attempt in range(TRIES):
            sent = {"Content-Type": "video/mp4", **headers}
            if start:
                sent["Content-Range"] = f"bytes {start}-{size - 1}/{size}"
            try:
                r = await client.put(where, content=data[start:], headers=sent, timeout=SEND_TIMEOUT)
            except (httpx.ConnectError, httpx.ConnectTimeout):  # nothing was sent
                r = None
            except httpx.HTTPError:
                r, maybe = None, True
            if r is not None and r.status_code in (200, 201):
                return _done(r)
            if r is not None and r.status_code not in (500, 502, 503, 504):
                # a 4xx will not get better by trying again; after a lost reply it can mean "already done"
                if r.status_code != 308 and (maybe or r.is_success):
                    raise MaybePosted(MAYBE)
                raise Unreadable(_why(r))
            maybe = maybe or r is not None
            await asyncio.sleep(BACKOFF * 2**attempt)
            where_now = await _resume_point(client, where, headers, size)
            if isinstance(where_now, str):
                return where_now  # it had already arrived
            if where_now is None:
                start = 0
            else:
                start, maybe = where_now, False
    if maybe:
        raise MaybePosted(MAYBE)
    raise Unreadable("YouTube did not take the whole video")


async def _report(
    client: httpx.AsyncClient, token: str, start: date, end: date, video: str = ""
) -> tuple[int, float] | None:
    """The engaged views and the average share watched (in percent) of one video, or of the whole channel.
    None when YouTube gave no usable answer for it."""
    query = {
        "ids": "channel==MINE",
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "metrics": "engagedViews,averageViewPercentage",
    }
    if video:
        query["filters"] = f"video=={video}"
    try:
        r = await client.get(RESULTS_URL, params=query, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError:  # its text can hold the address, so it is not kept
        raise Unreadable("YouTube could not be reached") from None
    if r.status_code in (401, 403):
        raise NotAllowed(
            "turn on the YouTube Analytics API in your Google project, then run the YouTube login again and"
            " tick both permissions"
        )
    try:
        body = r.json()
        views, watched = body["rows"][0] if body.get("rows") else (0, 0)  # no rows: nobody watched it
        good = r.status_code == 200 and body["kind"] == "youtubeAnalytics#resultTable"
        # the upper limits keep out infinity and what the database cannot hold: one such row breaks every pick
        return (int(views), float(watched)) if good and 0 <= views < 1e15 and 0 <= watched < 1e6 else None
    except (ValueError, OverflowError, KeyError, IndexError, TypeError, AttributeError):
        return None


def _pacific_day(at: datetime) -> date:
    """The day it is for YouTube, which counts in Pacific time. Worked out here because Python has no time
    zone data on Windows: summer time runs from the second Sunday of March to the first one of November."""
    start, end = datetime(at.year, 3, 8, 10, tzinfo=UTC), datetime(at.year, 11, 1, 9, tzinfo=UTC)
    start, end = (d + timedelta(days=6 - d.weekday()) for d in (start, end))
    return (at.astimezone(UTC) - timedelta(hours=7 if start <= at < end else 8)).date()


async def results(
    s: Settings,
    videos: Sequence[tuple[str, datetime]],
    *,
    stop: Callable[[], bool],
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, tuple[int, float]]:
    """How each video (its id and when it went up) did in its first seven days. One without a usable answer
    is left out. Raises Unreadable, with a fixed reason, when nothing can be read."""
    out, failed = {}, None
    async with httpx.AsyncClient(timeout=START_TIMEOUT, transport=transport) as client:
        token = await oauth.access_token(client, *_values(s), WHAT)
        for video, uploaded in videos:
            if stop():
                break
            try:
                day = _pacific_day(uploaded)
                got = await _report(client, token, day, day + timedelta(days=6), video)
            except Unreadable as e:
                if failed:  # one bad video must not cost the others; a second failure is YouTube or the line
                    failed = e if isinstance(e, NotAllowed) else failed  # the owner can fix that one
                    break
                failed = e
                continue
            if got:
                out[video] = got
    if failed and not out:
        raise failed
    return out


def _cmd_login(env_file: Path, **kwargs: Any) -> int:
    """Sign in once and append the three settings to env_file. Takes the keyword arguments of oauth.login."""

    async def verify(client_id: str, client_secret: str, refresh: str, transport) -> str:
        async with httpx.AsyncClient(timeout=oauth.TIMEOUT, transport=transport) as client:
            token = await oauth.access_token(client, client_id, client_secret, refresh, WHAT)
            day = date.today() - timedelta(days=1)
            if await _report(client, token, day, day) is None:
                raise Unreadable("YouTube did not share the numbers; try again later")
        return "Google accepted the sign-in: Ahmad can upload videos to this channel and see how they do"

    return oauth.login(
        env_file,
        prefix="YOUTUBE_",
        scope=SCOPE,
        hint="Turn on the YouTube Analytics API in your Google project first. Then sign in with the Google"
        " account that owns the getlaree channel and tick both permissions: upload videos, and see your"
        " YouTube data.",
        what=WHAT,
        verify=verify,
        **kwargs,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ahmad.core.youtube", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="sign in to Google and save the YouTube settings").add_argument(
        "--env-file", type=Path, default=STAGING
    )
    return _cmd_login(parser.parse_args(argv).env_file)


if __name__ == "__main__":
    raise SystemExit(main())
