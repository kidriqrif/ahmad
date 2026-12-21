"""Which other platforms a finished video is also posted to (spec/SPEC-uploads.md, section 8).

A platform is used only when its name is in `crosspost_to` AND all of its own settings are filled in, so
nothing goes anywhere until the owner switches that platform on. Each platform module offers
`async post(s, conn, path, title, description, *, transport=None) -> id` and raises `oauth.Unreadable` with a
fixed reason when it cannot."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from ahmad.core import oauth
from ahmad.core.config import Settings

NAMES = {"facebook": "Facebook", "instagram": "Instagram", "tiktok": "TikTok"}
Post = Callable[..., Awaitable[str]]


class MaybePosted(oauth.Unreadable):
    """A failure after the platform may already have accepted the post. Core never retries it (a retry
    could post the video twice); it marks the post failed and tells the owner to check the platform."""


def platforms() -> dict[str, tuple[Callable[[Settings], bool], Post]]:
    """Built on first use, so core imports a platform's code only once it is asked for."""
    from ahmad.core import meta, tiktok

    return {
        "facebook": (meta.facebook_configured, meta.post_facebook),
        "instagram": (meta.instagram_configured, meta.post_instagram),
        "tiktok": (tiktok.configured, tiktok.post),
    }


def wanted(s: Settings) -> list[str]:
    """The platforms the owner switched on, in a fixed order, known names only."""
    asked = {x.strip().casefold() for x in s.crosspost_to.split(",")}
    return [n for n in NAMES if n in asked]


def enabled(s: Settings) -> list[str]:
    """The wanted platforms that are also fully set up."""
    if not wanted(s):
        return []
    table = platforms()
    return [n for n in wanted(s) if n in table and table[n][0](s)]


def folder_of(s: Settings, video: int) -> Path:
    return s.video_dir / "jobs" / str(video)
