"""Messages to the owner's phone through a Telegram bot (free). An alert only says "come to the laptop". Its
text is fixed and holds nothing private, because everything passes through Telegram's servers in readable
form. The bot token sits in the request address, so it never goes into an error, a log or the audit log."""

from __future__ import annotations

import logging
import re

import httpx

from ahmad.core.config import Settings

TEXT = "I need your okay on something urgent. Answer me at the laptop."
CALM_TEXT = "I need your okay on something. Answer me at the laptop."  # an approval that waited, not urgent
MAX_TEXT = 4000  # Telegram refuses a message over 4096 characters
# what BotFather hands out, and nothing that could change the request address
_TOKEN = re.compile(r"\d{1,20}:[A-Za-z0-9_-]{20,64}")
_CHAT = re.compile(r"[1-9]\d{0,19}")  # a private chat: its id is the person's own positive number
# httpx logs every request's address at INFO, and these addresses hold the token
logging.getLogger("httpx").addFilter(lambda record: "/bot" not in record.getMessage())


class Unsent(Exception):
    """The alert did not get through this time (network, 5xx or 429). A later round may work."""


class Refused(Exception):
    """Telegram said no for good (a 4xx other than 429), so trying again would not help."""


def token_of(s: Settings) -> str:
    """The bot token, or "" when it is missing or not shaped like one."""
    token = s.telegram_bot_token.get_secret_value().strip() if s.telegram_bot_token else ""
    return token if _TOKEN.fullmatch(token) else ""


def chat_of(s: Settings) -> str:
    """The owner's chat id, or "" when it is missing, not a positive whole number, or too big for 64 bits (the
    ring request cannot carry that, and Telethon would then log the whole request)."""
    chat = s.telegram_owner_chat_id.strip()
    return chat if _CHAT.fullmatch(chat) and int(chat) < 2**63 else ""


def configured(s: Settings) -> bool:
    return bool(token_of(s) and chat_of(s))


def method_url(s: Settings, method: str) -> str:
    """The address of one bot method. Raises Refused unless the token is usable and the address is https."""
    if not configured(s):
        raise Refused("no valid bot token and chat id")
    if not s.ahmad_telegram_url.startswith("https://"):  # the token is in the address: never in the clear
        raise Refused("the Telegram address is not https")
    return f"{s.ahmad_telegram_url.rstrip('/')}/bot{token_of(s)}/{method}"


def check(r: httpx.Response) -> None:
    """Turn a bad answer into Unsent (try again later) or Refused (it will not work later either)."""
    if r.status_code == 429 or r.status_code >= 500:
        raise Unsent(f"HTTP {r.status_code}")
    if not r.is_success:
        raise Refused(f"HTTP {r.status_code}")  # 403 until the owner has pressed Start on the bot


async def send(s: Settings, text: str) -> None:
    """Send one message to the owner. Raises Unsent or Refused, never with the token in the message."""
    url = method_url(s, "sendMessage")
    try:
        async with httpx.AsyncClient() as c:
            r = await c.post(url, json={"chat_id": int(chat_of(s)), "text": text[:MAX_TEXT]}, timeout=10)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise Unsent(type(e).__name__) from None  # str(e) can hold the address, so only the type is kept
    check(r)


async def push(s: Settings, urgent: bool = True) -> None:
    """The approval alert: fixed text, nothing private. It says "urgent" only for an urgent approval."""
    await send(s, TEXT if urgent else CALM_TEXT)
