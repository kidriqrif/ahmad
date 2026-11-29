"""Turn a brain's reply into something that sounds right read aloud."""

from __future__ import annotations

import re

MAX_SENTENCES = 4

_SENT = re.compile(r"(?<=[.!?])\s+")


def sentences(text: str) -> list[str]:
    return [s for s in (p.strip() for p in _SENT.split(text)) if s]


def speakable(text: str) -> str:
    t = re.sub(r"```.*?```", " I've got some code for that. ", text, flags=re.S)
    t = re.sub(r"<think>.*?</think>", " ", t, flags=re.S)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)  # markdown link -> its label
    t = re.sub(r"https?://\S+|www\.\S+", "a link", t)
    t = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", t, flags=re.M)  # list markers
    t = re.sub(r"^\s*#+\s*", "", t, flags=re.M)
    t = re.sub(r"[*_`#|>~]+", "", t)
    # a line without end punctuation (a list item, a heading) becomes its own sentence
    t = re.sub(r"(?<![.!?:,;])\n+", ". ", t.strip())
    t = " ".join(t.split())
    parts = sentences(t)
    if len(parts) > MAX_SENTENCES:
        parts = parts[:MAX_SENTENCES] + ["Want more?"]
    return " ".join(parts)
