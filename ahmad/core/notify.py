"""Messages to the owner's phone through a Telegram bot (free). Everything passes through Telegram's servers
in readable form, so for a phone the owner has limited an alert is a fixed text that holds nothing private.
The bot token sits in the request address, so it never goes into an error, a log or the audit log."""

from __future__ import annotations

import logging
import re

import httpx

from ahmad.brains import hide_keys
from ahmad.core import word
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

    rest = ""  # from send_all: what was not sent ...
    some = False  # ... and whether anything was


class Refused(Exception):
    """Telegram said no for good (a 4xx other than 429), so trying again would not help."""

    rest = ""
    some = False


def pause(e: Unsent | Refused) -> int:
    """Seconds before anything is texted unasked again. A refusal lasts, as while the owner blocks the bot."""
    return 3600 if isinstance(e, Refused) else 60


class PhoneOnly(str):
    """An answer to hold for the phone, and not to say at the laptop."""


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


async def send(s: Settings, text: str) -> int:
    """Send one message to the owner. Returns its number, which Telegram counts up in a chat for both sides (0
    when the answer holds none). Raises Unsent or Refused, never with the token in the message."""
    url = method_url(s, "sendMessage")
    try:
        async with httpx.AsyncClient() as c:
            r = await c.post(
                url, json={"chat_id": int(chat_of(s)), "text": hide_keys(text)[:MAX_TEXT]}, timeout=10
            )
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise Unsent(type(e).__name__) from None  # str(e) can hold the address, so only the type is kept
    check(r)
    try:
        return int(r.json()["result"]["message_id"])
    except (ValueError, KeyError, TypeError):
        return 0


async def send_all(s: Settings, text: str) -> int:
    """Send a text of any length, in as many messages as it takes. Returns the number of the last one. The
    error it raises has in `rest` what did not get through."""
    text = hide_keys(text)  # before it is cut: half a key is not known for one
    size = MAX_TEXT // 2 if max(text, default="") > "\uffff" else MAX_TEXT  # Telegram counts an emoji as two
    sent, some = 0, False
    while text:
        try:
            if text[:size].strip():  # it refuses a blank message
                sent = await send(s, text[:size])
                some = True
        except (Unsent, Refused) as e:
            e.rest, e.some = text, some
            raise
        text = text[size:]
    return sent


async def send_piece(s: Settings, piece: str) -> int:
    """Send what an agent wrote as a Word file. Returns the number of the message. Raises as send() does."""
    url, piece = method_url(s, "sendDocument"), hide_keys(piece)
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    try:
        file = {"document": (word.file_name(piece), word.docx(piece), kind)}
    except Exception as e:  # it then goes as text
        raise Refused(type(e).__name__) from None
    try:
        async with httpx.AsyncClient() as c:
            r = await c.post(url, data={"chat_id": chat_of(s)}, files=file, timeout=60)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise Unsent(type(e).__name__) from None  # str(e) can hold the address
    check(r)
    try:
        return int(r.json()["result"]["message_id"])
    except (ValueError, KeyError, TypeError):
        return 0


async def push(s: Settings, urgent: bool = True, about: str = "") -> int:
    """The approval alert: `about`, or a fixed text with nothing private. "Urgent" only for an urgent one."""
    return await send(s, about or (TEXT if urgent else CALM_TEXT))
