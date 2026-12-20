"""The ring-only phone call to the owner (spec/SPEC-computer-control.md, "Calling the owner"). A second
Telegram account, the "ringer", calls the owner's account and hangs up after about 30 seconds. It never
speaks, never listens, and sends or reads no message: the only requests this code makes are the three needed
to place and end a call (the real client also makes its normal connection requests, such as GetUsers,
GetState and GetDifference). The session string is a full key to the ringer account, so it never goes into an
error, a log or the audit log.

The owner signs the ringer in once, in their own terminal:  python -m ahmad.core.ringer login
and can try a call before importing the settings:           python -m ahmad.core.ringer ring"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import hashlib
import logging
import re
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.contacts import ImportContactsRequest
from telethon.tl.functions.messages import GetDhConfigRequest
from telethon.tl.functions.phone import DiscardCallRequest, RequestCallRequest
from telethon.tl.types import (
    InputPeerUser,
    InputPhoneCall,
    InputPhoneContact,
    InputUser,
    PhoneCallDiscardReasonMissed,
    PhoneCallProtocol,
)
from telethon.tl.types.messages import DhConfig

from ahmad.core import notify
from ahmad.core.config import Settings

# Telethon logs a request that failed to encode in full, and that request holds the owner's access hash
logging.getLogger("telethon").setLevel(logging.CRITICAL)

RING_SECONDS = 30
CLEANUP_SECONDS = 10  # the most that hanging up or disconnecting may take
REPLY_SECONDS = 5  # how long to wait for the answer to a call request that a halt or the time limit cut short
DEFAULT_ENV = Path.home() / ".ahmad-staging" / "ahmad.env"
_RINGER_KEY = re.compile(r"\s*(?:export\s+)?TELEGRAM_RINGER_\w*\s*=\s*\S", re.IGNORECASE)  # a non-blank value

_lock = asyncio.Lock()  # one call at a time


class RingFailed(Exception):
    """The call was not placed. The message is a fixed short reason, never server text or a secret."""


def _secret(value: Any) -> str:
    return value.get_secret_value().strip() if value else ""


def _missing(s: Settings) -> list[str]:
    """The names of the settings that stop a call. Only names, never values. A hash that does not fit in
    64 bits cannot be sent: Telethon would fail with struct.error."""
    have = {
        "TELEGRAM_RINGER_API_ID": s.telegram_ringer_api_id > 0,
        "TELEGRAM_RINGER_API_HASH": bool(_secret(s.telegram_ringer_api_hash)),
        "TELEGRAM_RINGER_SESSION": bool(_secret(s.telegram_ringer_session)),
        "TELEGRAM_RINGER_OWNER_ACCESS": 0 < abs(s.telegram_ringer_owner_access) < 2**63,  # it can be negative
        "TELEGRAM_OWNER_CHAT_ID": bool(notify.chat_of(s)),
    }
    return [name for name, ok in have.items() if not ok]


def configured(s: Settings) -> bool:
    return not _missing(s)


def _client(s: Settings) -> TelegramClient:
    """The real client. It receives no updates, so the ringer cannot hear anything."""
    return TelegramClient(
        StringSession(_secret(s.telegram_ringer_session)),
        s.telegram_ringer_api_id,
        _secret(s.telegram_ringer_api_hash),
        receive_updates=False,
        connection_retries=1,
        request_retries=1,
        timeout=10,
    )


async def _quiet(coro: Any) -> None:
    """Run a cleanup step that may fail without hiding the real outcome (the other side may have hung up)."""
    with contextlib.suppress(Exception):
        await asyncio.wait_for(coro, CLEANUP_SECONDS)


def _call_of(placed: Any) -> InputPhoneCall:
    return InputPhoneCall(placed.phone_call.id, placed.phone_call.access_hash)


async def _clean_up(client: Any, call: InputPhoneCall | None, request: asyncio.Future | None) -> None:
    """Hang up the call, then disconnect. ring() shields this, so a second halt cannot skip the disconnect."""
    if call is None and request is not None:
        # a halt or the time limit came while the call request was on its way: its answer may still arrive
        if not request.done():
            await asyncio.wait({request}, timeout=REPLY_SECONDS)
            if not request.done():
                request.cancel()  # no answer: nothing can be hung up, and Telegram ends the call itself
        if request.done() and not request.cancelled() and request.exception() is None:
            with contextlib.suppress(Exception):
                call = _call_of(request.result())
    if call is not None:
        hang_up = DiscardCallRequest(
            peer=call, duration=0, reason=PhoneCallDiscardReasonMissed(), connection_id=0
        )
        await _quiet(client(hang_up))
    await _quiet(client.disconnect())


async def ring(
    s: Settings, *, client_factory: Callable[[Settings], Any] | None = None, wait: float = RING_SECONDS
) -> None:
    """Ring the owner's Telegram for `wait` seconds, then hang up. Raises RingFailed with a fixed message.
    Cancelling it (a halt) still hangs up and disconnects before the cancellation goes on."""
    if not configured(s):
        raise RingFailed("the ringer is not set up")
    async with _lock:
        client = call = request = None
        try:
            client = (client_factory or _client)(s)
            await client.connect()
            if not await client.is_user_authorized():
                raise RingFailed("the ringer is not signed in")
            # Only the opening of the key exchange is sent: the call is never answered, so it never completes
            dh = await client(GetDhConfigRequest(version=0, random_length=256))
            if not isinstance(dh, DhConfig):
                raise RingFailed("Telegram sent an unexpected answer")
            p = int.from_bytes(dh.p, "big")
            g_a = pow(dh.g, 2 + secrets.randbelow(p - 3), p).to_bytes(256, "big")  # the exponent is in 2..p-2
            # its own task, so a halt during the round trip does not lose the call that Telegram places
            request = asyncio.ensure_future(
                client(
                    RequestCallRequest(
                        user_id=InputUser(int(notify.chat_of(s)), s.telegram_ringer_owner_access),
                        g_a_hash=hashlib.sha256(g_a).digest(),
                        protocol=PhoneCallProtocol(
                            min_layer=65,
                            max_layer=92,
                            library_versions=["3.0.0"],
                            udp_p2p=True,
                            udp_reflector=True,
                        ),
                        video=False,
                        random_id=secrets.randbits(31),
                    )
                )
            )
            call = _call_of(await asyncio.shield(request))
            await asyncio.sleep(wait)
        except RingFailed:
            raise
        except Exception as e:
            raise RingFailed(
                f"ring failed: {type(e).__name__}"
            ) from None  # never str(e): it may hold a secret
        finally:
            if client is not None:
                cleanup = asyncio.ensure_future(_clean_up(client, call, request))
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:  # halted again: the hang-up and disconnect still finish
                    await asyncio.wait({cleanup})
                    raise


# --- the owner's terminal: sign the ringer in once, and try a call before importing the settings ---


def _login_client(api_id: int, api_hash: str) -> TelegramClient:
    return TelegramClient(StringSession(), api_id, api_hash, receive_updates=False, connection_retries=1)


async def _find_owner(client: Any, ref: str) -> tuple[int, int]:
    """The owner's id and the access hash this ringer account holds for them, from a @username or a phone."""
    if ref.lstrip("+").replace(" ", "").isdigit():
        phone = ref.replace(" ", "")
        found = await client(ImportContactsRequest([InputPhoneContact(0, phone, "Owner", "")]))
        if not found.users:
            raise RingFailed("Telegram has no account for that phone number")
        return found.users[0].id, found.users[0].access_hash
    peer = await client.get_input_entity(ref)
    if not isinstance(peer, InputPeerUser):
        raise RingFailed("that name is not a person's account")
    return peer.user_id, peer.access_hash


async def _sign_in(client: Any, phone: str, owner_ref: str, ask: Callable, ask_secret: Callable):
    try:
        await client.start(
            phone=phone,
            code_callback=lambda: ask("Login code that Telegram sent to the ringer: "),
            password=lambda: ask_secret("Two-step password of the ringer (only if it has one): "),
        )
        owner_id, access = await _find_owner(client, owner_ref)
        return client.session.save(), owner_id, access
    finally:
        await client.disconnect()


def _append_env(path: Path, lines: list[str]) -> None:
    """Add lines to the end of the file, on a line of their own. Nothing already there is changed."""
    old = path.read_text("utf-8-sig", errors="replace") if path.exists() else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(("\n" if old and not old.endswith("\n") else "") + "\n".join(lines) + "\n")


def _cmd_login(
    env_file: Path,
    *,
    client_factory: Callable[[int, str], Any] | None = None,
    ask: Callable = input,
    ask_secret: Callable = getpass.getpass,
) -> int:
    """Sign the ringer in and append the four settings to env_file. Prints no value. Returns the exit code."""
    # Blank TELEGRAM_RINGER_ lines (as in ahmad.env.example) are fine. A line with a value is never replaced.
    old = env_file.read_text("utf-8-sig", errors="replace") if env_file.exists() else ""
    if any(_RINGER_KEY.match(line) for line in old.splitlines()):
        print(f"{env_file} already has TELEGRAM_RINGER_ settings; delete those lines first, nothing changed")
        return 1
    try:
        api_id = int(ask("Ringer api id (from my.telegram.org): "))
        api_hash = ask_secret("Ringer api hash: ").strip()
        phone = ask("Ringer phone number, with country code: ").strip()
        owner_id = int(ask("Your own Telegram numeric id (the same as TELEGRAM_OWNER_CHAT_ID): "))
        owner_ref = ask("Your own @username, or your phone number with country code: ").strip()
    except ValueError:
        print("the api id and your id must be whole numbers; nothing saved")
        return 1
    if api_id <= 0 or owner_id <= 0 or not (api_hash and phone and owner_ref):
        print("every answer is needed; nothing saved")
        return 1
    try:
        client = (client_factory or _login_client)(api_id, api_hash)
        session, found_id, access = asyncio.run(_sign_in(client, phone, owner_ref, ask, ask_secret))
    except RingFailed as e:
        print(f"login failed: {e}")
        return 1
    except Exception as e:
        print(f"login failed: {type(e).__name__}")  # never str(e)
        return 1
    if found_id != owner_id:
        print("that account is not the id you gave; nothing saved")
        return 1
    if not (isinstance(access, int) and 0 < abs(access) < 2**63):  # Telethon may return None
        print("Telegram gave no usable access hash for that account; nothing saved")
        return 1
    _append_env(
        env_file,
        [
            f"TELEGRAM_RINGER_API_ID={api_id}",
            f"TELEGRAM_RINGER_API_HASH={api_hash}",
            f"TELEGRAM_RINGER_SESSION={session}",
            f"TELEGRAM_RINGER_OWNER_ACCESS={access}",
        ],
    )
    print(f"saved 4 settings to {env_file}; now run ahmad-setup.ps1 import-env")
    return 0


def _cmd_ring(
    env_file: Path,
    *,
    client_factory: Callable[[Settings], Any] | None = None,
    wait: float = RING_SECONDS,
    ask: Callable = input,
) -> int:
    """Place one test call using the settings in env_file. Returns the exit code."""
    try:
        s = Settings(_env_file=env_file)
    except ValueError:  # a value that does not parse; the message could repeat it, so it is not shown
        print(f"{env_file} has a setting that is not valid")
        return 1
    if _missing(s) == ["TELEGRAM_OWNER_CHAT_ID"]:  # that id went into ahmad.env long ago, not into this file
        owner_id = ask("Your own Telegram numeric id (the same as TELEGRAM_OWNER_CHAT_ID): ").strip()
        s = s.model_copy(update={"telegram_owner_chat_id": owner_id})
    if missing := _missing(s):
        print("the ringer is not set up; missing: " + ", ".join(missing))
        return 1
    print(f"ringing the owner for {wait:g} seconds")
    try:
        asyncio.run(ring(s, client_factory=client_factory, wait=wait))
    except RingFailed as e:
        print(e)
        return 1
    print("the call has ended")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ahmad.core.ringer", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("login", "sign the ringer in and save its settings"),
        ("ring", "place one test call"),
    ):
        sub.add_parser(name, help=text).add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    args = parser.parse_args(argv)
    return (_cmd_login if args.command == "login" else _cmd_ring)(args.env_file)


if __name__ == "__main__":
    raise SystemExit(main())
