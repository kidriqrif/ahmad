"""Phone alerts through a Telegram bot (free). An alert only says "come to the laptop". The text is fixed and
holds nothing private, because it passes through Telegram's servers in readable form. The bot token sits in
the request address, so it never goes into an error, a log or the audit log."""

from __future__ import annotations

import re

import httpx

from ahmad.core.config import Settings

TEXT = "I need your okay on something urgent. Answer me at the laptop."
# what BotFather hands out, and nothing that could change the request address
_TOKEN = re.compile(r"\d{1,20}:[A-Za-z0-9_-]{20,64}")
_CHAT = re.compile(r"[1-9]\d{0,19}")  # a private chat: its id is the person's own positive number


class Unsent(Exception):
    """The alert did not get through this time (network, 5xx or 429). A later round may work."""


class Refused(Exception):
    """Telegram said no for good (a 4xx other than 429), so trying again would not help."""


def token_of(s: Settings) -> str:
    """The bot token, or "" when it is missing or not shaped like one."""
    token = s.telegram_bot_token.get_secret_value().strip() if s.telegram_bot_token else ""
    return token if _TOKEN.fullmatch(token) else ""


def chat_of(s: Settings) -> str:
    """The owner's chat id, or "" when it is missing or not a positive whole number."""
    chat = s.telegram_owner_chat_id.strip()
    return chat if _CHAT.fullmatch(chat) else ""


def configured(s: Settings) -> bool:
    return bool(token_of(s) and chat_of(s))


async def push(s: Settings) -> None:
    """Send one alert to the owner. Raises Unsent or Refused, never with the token in the message."""
    if not configured(s):
        raise Refused("no valid bot token and chat id")
    if not s.ahmad_telegram_url.startswith("https://"):  # the token is in the address: never in the clear
        raise Refused("the Telegram address is not https")
    try:
        async with httpx.AsyncClient() as c:
            r = await c.post(
                f"{s.ahmad_telegram_url.rstrip('/')}/bot{token_of(s)}/sendMessage",
                json={"chat_id": int(chat_of(s)), "text": TEXT},
                timeout=10,
            )
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise Unsent(type(e).__name__) from None  # str(e) can hold the address, so only the type is kept
    if r.status_code == 429 or r.status_code >= 500:
        raise Unsent(f"HTTP {r.status_code}")
    if not r.is_success:
        raise Refused(f"HTTP {r.status_code}")  # 403 until the owner has pressed Start on the bot
