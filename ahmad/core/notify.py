"""Phone alerts through ntfy (a free push service). One-way: the phone cannot answer anything, so an alert
only says "come to the laptop". The text is fixed and holds nothing private, because anyone who learns the
topic name can read the topic. The topic name never goes into an error, a log or the audit log."""

from __future__ import annotations

import re

import httpx

from ahmad.core.config import Settings

TITLE = "Ahmad"
TEXT = "I need your okay on something urgent. Answer me at the laptop."
_TOPIC = re.compile(r"[A-Za-z0-9_-]{1,64}")  # what ntfy allows, and nothing that could change the URL


class Unsent(Exception):
    """The alert did not get through this time (network, 5xx or 429). A later round may work."""


class Refused(Exception):
    """The service said no for good (a 4xx other than 429), so trying again would not help."""


def topic_of(s: Settings) -> str:
    """The topic name, or "" when it is missing or not a valid name."""
    name = s.ntfy_topic.get_secret_value().strip() if s.ntfy_topic else ""
    return name if _TOPIC.fullmatch(name) else ""


async def push(s: Settings) -> None:
    """Send one max-priority alert. Raises Unsent or Refused, never with the topic in the message."""
    topic = topic_of(s)
    if not topic:
        raise Refused("no valid topic")
    if not s.ahmad_ntfy_url.startswith("https://"):  # the topic is part of the address: never in the clear
        raise Refused("the ntfy address is not https")
    try:
        async with httpx.AsyncClient() as c:
            r = await c.post(
                f"{s.ahmad_ntfy_url.rstrip('/')}/{topic}",
                content=TEXT.encode(),
                headers={"Title": TITLE, "Priority": "urgent", "Tags": "warning"},
                timeout=10,
            )
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise Unsent(type(e).__name__) from None  # str(e) can hold the URL, so only the type is kept
    if r.status_code == 429 or r.status_code >= 500:
        raise Unsent(f"HTTP {r.status_code}")
    if not r.is_success:
        raise Refused(f"HTTP {r.status_code}")
