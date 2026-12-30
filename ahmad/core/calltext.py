"""The fixed lines Ahmad says on a phone call (spec/SPEC-calls.md, section 6.1). Core and the child both read
this table: for a fixed line core sends a KEY and the child speaks the words. Everything else Ahmad says is
free text that core sends in a "speak" command; it lives in memory only and never goes into a log, an
exception, an event or a file.

Standard library only, so no heavy module is imported just to know what is said.

A line holds nothing private: a call can be overheard. And no line matches any spoken command
(intents.is_kill, intents.match_reply), in case the owner's speaker plays Ahmad's voice back into the
microphone and the transcript is one of these lines."""

from __future__ import annotations

LINES: dict[str, str] = {
    "alert_urgent": "Hey, it's Ahmad. I've got something urgent for you.",
    "alert_calm": "Hey, it's Ahmad. I've got a quick one for you.",
    "hello": "Hey, it's Ahmad. What do you need?",  # the owner called him
    "sorted": "Never mind, that one's been answered already. Anything else?",
    "on_it": "Sure, give me a moment.",  # same as assistant.ON_IT
    "still_on_it": "Still working on it.",
    "result_later": "I'm still working on that. I'll leave the result on the laptop.",
    "text_later": "I'm still working on that. I'll text you the result.",
    "no_stop": "I only take that one at the laptop or by text.",
    "didnt_catch": "Sorry, I didn't catch that.",
    "goodbye": "Goodbye.",
}


def line(key: str) -> str:
    """The words for a key. Raises KeyError for a key that is not in the table."""
    return LINES[key]


def opening_key(urgent: bool) -> str:
    """The first line of a call: the urgent one when any approval due in this ring is urgent."""
    return "alert_urgent" if urgent else "alert_calm"
