"""Spoken commands, matched locally on the transcript before any brain sees it.

All phrasings live in the tables below: adding one is a one-line change plus its test.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Halts everything. Matched as whole words ANYWHERE, so it fires mid-sentence. A false match only
# stops Ahmad, which is the safe direction.
KILL = ["stop everything", "stop all", "halt everything", "emergency stop"]

# Whole-utterance commands. `loosens` ones make Ahmad do more, so they need a verified speaker.
COMMANDS: dict[str, tuple[bool, list[str]]] = {
    "resume": (True, ["carry on", "resume", "start again", "you can carry on"]),
    "pause_autonomy": (
        False,
        ["pause autonomy", "dont do anything on your own", "stop doing things on your own"],
    ),
    "resume_autonomy": (True, ["resume autonomy", "you can do things on your own again"]),
    "start_fresh": (False, ["start fresh", "start over", "new conversation", "forget this conversation"]),
    "status": (False, ["are you there", "status", "how are you doing", "are you stopped"]),
}

# Brain overrides: removed from the utterance; the rest goes to the router.
OVERRIDES = {
    "claude": ["use claude for this", "ask claude", "use claude"],
    "nim": ["use nim for this", "use nim", "use nvidia"],
    "local": ["do it locally", "use local for this", "use the local model", "keep it local", "locally"],
}

_LEAD = re.compile(r"^(?:(?:hey|ok|okay|eh|oi|yo)\s+)?(?:ahmad|ahmed)\b\s*")
_FILLER = re.compile(r"\b(?:please|can you|could you)\b")


def normalise(text: str) -> str:
    t = text.lower().replace("'", "").replace("’", "")
    t = re.sub(r"[^a-z0-9: ]+", " ", t)
    t = re.sub(r"(?<!\d):|:(?!\d)", " ", t)  # keep the colon only in clock times like 7:30
    t = " ".join(t.split())
    t = _LEAD.sub("", t)
    return " ".join(t.split())


def _phrase_re(p: str) -> re.Pattern:
    return re.compile(r"\b" + r"\s+".join(map(re.escape, p.split())) + r"\b")


_KILL_RE = [_phrase_re(p) for p in KILL]


def is_kill(text: str) -> bool:
    n = normalise(text)
    return any(r.search(n) for r in _KILL_RE)


@dataclass
class Command:
    name: str
    loosens: bool


def match_command(text: str) -> Command | None:
    n = " ".join(_FILLER.sub(" ", normalise(text)).split())
    for name, (loosens, phrases) in COMMANDS.items():
        if n in phrases:
            return Command(name, loosens)
    return None


def split_override(text: str) -> tuple[str | None, str]:
    """('claude', 'rest of the request') if the owner forced a brain, else (None, text)."""
    low = text.lower()
    for brain, phrases in OVERRIDES.items():
        for p in phrases:
            m = _phrase_re(p).search(low)
            if m:
                rest = (text[: m.start()] + text[m.end() :]).strip(" ,.;:-")
                return brain, " ".join(rest.split())
    return None, text
