"""The messages between core and the call child, and the limits of a call (spec/SPEC-calls.md, sections 4
and 5).

Standard library only: core and the child both import it, and core must stay free of every heavy dependency.
One message is one JSON object on one line (UTF-8, LF, at most MAX_LINE_BYTES). A decoder never puts the line,
or any part of it, into an error: a line can hold what the owner said, or what Ahmad is to say to them, and
neither ever goes into a log."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any

PROTOCOL_VERSION = 1
RING_SECONDS = 30  # how long the child waits for an answer (equals ringer.RING_SECONDS, a test pins it)
READY_SECONDS = 45  # core waits this long for "ready"
MAX_CALL_SECONDS = 420  # from "connected" to hang-up: 7 minutes in all
SILENCE_SECONDS = 15  # the owner has this long to start talking
LISTEN_MAX_SECONDS = 20  # longest single utterance
# Deaf for this long after Ahmad stops speaking (his echo). At 0.7 it cut off the start of quick replies on a
# real call: "hello" became "low". The echo itself is left to the phone, which removes it (unverified).
SETTLE_SECONDS = 0.3
HARD_LIMIT_SECONDS = 570  # the child's whole life, enforced by both sides
EXIT_GRACE_SECONDS = 10  # between a hang-up request and kill()
# The whole line counts, the LF included: the same rule for encode and decode, and the stricter reading.
MAX_LINE_BYTES = 4096
MAX_HEARD_CHARS = 500  # the transcript is cut here
MAX_SPEAK_CHARS = 900  # the longest free text of one "speak" command
SPEECH_KEY = "speech"  # the key of the "spoke" event after a "speak"; never a key of calltext.LINES

# Codes the child may send in "ended". Only the code ever leaves the child about a failure, never an
# exception message, because those can carry server text or the owner's access hash.
CHILD_REASONS = frozenset(
    {
        "owner_hung_up",
        "declined",
        "busy",
        "no_answer",
        "ring_failed",
        "not_signed_in",
        "not_configured",
        "media_failed",
        "max_time",
        "hangup_by_core",
        "models_missing",
        "audio_failed",
        "internal_error",
    }
)
# Codes only core assigns (the child never sent "ended", or core itself ended a healthy call).
CORE_REASONS = frozenset(
    {
        "child_start_failed",
        "ready_timeout",
        "child_died_early",
        "child_died",
        "hard_limit",
        "halted",
        "protocol_error",
        "silence",
        "said_bye",
    }
)
# The only reasons that may lead to the plain ring, and only while core has not seen "ringing" (section 10).
FALLBACK_REASONS = frozenset(
    {
        "child_start_failed",
        "ready_timeout",
        "child_died_early",
        "internal_error",
        "models_missing",
        "audio_failed",
        "protocol_error",
    }
)


class ProtocolError(ValueError):
    """A line is not a valid message. The text is fixed and never quotes the line."""


def encode(msg: dict) -> bytes:
    """One compact JSON line ending in LF. Raises ValueError when it is over MAX_LINE_BYTES (LF included)."""
    # ensure_ascii=False: escaped, a 500 character transcript of 4-byte characters would not fit in one line
    line = json.dumps(msg, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    if len(line) > MAX_LINE_BYTES:
        raise ValueError("the message is longer than MAX_LINE_BYTES")
    return line


def _refuse_constant(_name: str) -> Any:
    raise ValueError("NaN and Infinity are not JSON")


def _load(line: bytes) -> dict:
    if not isinstance(line, bytes | bytearray) or len(line) > MAX_LINE_BYTES:
        raise ProtocolError("the line is not bytes or is too long")
    try:
        msg = json.loads(bytes(line).decode("utf-8"), parse_constant=_refuse_constant)
    except (ValueError, RecursionError):  # bad UTF-8 and bad JSON are both ValueErrors; deep nesting is not
        raise ProtocolError("the line is not JSON") from None  # `from None`: the cause holds the whole line
    if not isinstance(msg, dict):
        raise ProtocolError("the line is not one JSON object")
    return msg


def _text(v: Any) -> bool:
    return isinstance(v, str)


def _seconds(v: Any) -> bool:
    """A finite number that is not negative. bool is an int in Python and is refused."""
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def _reason(v: Any) -> bool:
    return isinstance(v, str) and v in CHILD_REASONS  # only codes the child may send


# Each event and the fields it must have. A field that is not listed here is dropped by decode_event.
_EVENTS: dict[str, dict[str, Callable[[Any], bool]]] = {
    "ready": {"v": lambda v: type(v) is int and v == PROTOCOL_VERSION},
    "ringing": {},
    "incoming": {},  # the owner is calling Ahmad (only a child started with --answer sends it)
    "connected": {},
    "spoke": {"key": _text},
    "heard": {"text": _text, "seconds": _seconds},
    "silence": {},
    # the only thing the child ever refuses is a "say" key it does not know
    "refused": {"what": lambda v: v == "say"},
    "ended": {"reason": _reason, "seconds": _seconds},
}


def decode_event(line: bytes) -> dict:
    """A line from the child. Checks the event name, the field types and the reason code. Returns the known
    fields only. A `heard` text over MAX_HEARD_CHARS is cut, not refused: a long transcript is harmless, and
    refusing it would end the call as a protocol error. Raises ProtocolError."""
    msg = _load(line)
    name = msg.get("event")
    schema = _EVENTS.get(name) if isinstance(name, str) else None
    if schema is None:
        raise ProtocolError("unknown event")
    if not all(field in msg and ok(msg[field]) for field, ok in schema.items()):
        raise ProtocolError("a field is missing or has the wrong type")
    event = {"event": name, **{field: msg[field] for field in schema}}
    if name == "heard":
        event["text"] = event["text"][:MAX_HEARD_CHARS]
    return event


def decode_command(line: bytes) -> dict:
    """A line from core: {"say": key, "listen": bool}, {"speak": text, "listen": bool} or {"hangup": True}.
    listen defaults to False. `say` is only checked to be text: whether the key is in calltext.LINES is for
    the child to decide, so that it can answer an unknown key with a "refused" event. `speak` is free text,
    not blank and at most MAX_SPEAK_CHARS. Raises ProtocolError."""
    msg = _load(line)
    if sum(name in msg for name in ("say", "speak", "hangup")) != 1:
        raise ProtocolError("a command is exactly one of say, speak and hangup")
    if "hangup" in msg:
        if msg["hangup"] is not True:
            raise ProtocolError("hangup must be true")
        return {"hangup": True}
    listen = msg.get("listen", False)
    if not isinstance(listen, bool):
        raise ProtocolError("a field has the wrong type")
    if "speak" in msg:
        text = msg["speak"]
        if not _text(text) or not text.strip() or len(text) > MAX_SPEAK_CHARS:
            raise ProtocolError("speak must be text that is not blank and not too long")
        return {"speak": text, "listen": listen}
    if not _text(msg["say"]):
        raise ProtocolError("a field has the wrong type")
    return {"say": msg["say"], "listen": listen}
