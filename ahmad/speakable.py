"""Turn a brain's reply into something that sounds right read aloud."""

from __future__ import annotations

import re

MAX_SENTENCES = 4

_SENT = re.compile(r"(?<=[.!?])\s+")
_TITLE = re.compile(r"\b(?:Dr|Mr|Mrs|Ms|Prof|St|vs|e\.g|i\.e)\.$", re.I)  # a name or example follows
_ABBR = re.compile(r"(?:\b(?:[a-z]\.){2,}|\betc\.)$", re.I)  # p.m., U.S., etc.: may end a sentence or not


def sentences(text: str) -> list[str]:
    """Split after . ! or ?, but not after a title ("Dr. Tan") or inside an abbreviation ("3 p.m. today")."""
    out: list[str] = []
    for p in (p.strip() for p in _SENT.split(text)):
        if not p:
            continue
        if out and (_TITLE.search(out[-1]) or (_ABBR.search(out[-1]) and p[0].islower())):
            out[-1] += " " + p
        else:
            out.append(p)
    return out


# where a voice can breathe: after , ; : (not inside 10:30 or 1,000). Not at a dash: titles have them.
_PAUSE = re.compile(r"(?<=[,;:])\s+")


# ... and before a word that starts a new part of the sentence
_PART = re.compile(r"(?<=[,;:])\s+|\s+(?=(?:and|but|because|so|which|when|while|if|then|until)\s)", re.I)


def chunks(text: str, soon: bool = False) -> list[str]:
    """What the voice makes and plays one at a time. A piece is made whole before its first sound, so a long
    sentence is cut at its pauses, into pieces of at least 25 characters. `soon`: this starts an answer, and
    each 30 characters take the voice about 0.6 seconds, so the first piece is a short one."""
    if soon and len(text) > 40:
        for cut in _PART.finditer(text):
            if 12 <= cut.start() <= 60 and len(text) - cut.end() >= 12:
                return [text[: cut.start()], *chunks(text[cut.end() :])]
            if cut.start() > 60:
                break
    out: list[str] = []
    for sentence in sentences(text):
        if len(sentence) <= 80:
            out.append(sentence)
            continue
        piece, first = "", len(out)
        for part in _PAUSE.split(sentence):
            piece = f"{piece} {part}".strip()
            if len(piece) >= 25:
                out.append(piece)
                piece = ""
        if piece and len(out) > first:
            out[-1] += f" {piece}"  # a short tail alone comes out slurred
        elif piece:
            out.append(piece)
    return [p for p in out if any(map(str.isalnum, p))]  # the voice fails on a "---"


# account, card and phone numbers: five or more digits, or digit groups. Not dates, times or decimals.
# (?>...) keeps "123 456 789.01" whole: no shorter part of it is replaced instead. \s takes no-break spaces.
_LONG_NUMBER = re.compile(r"(?<!\d)(?<!\d\.)(?>\d{3,}(?:[\s-]\d{3,})+|\d{5,})(?!\d|\.\d)")


def without_long_numbers(text: str) -> str:
    """For what was read off the screen: a window title can hold the owner's account number."""
    return _LONG_NUMBER.sub("a number", text)


def speakable(text: str) -> str:
    t = re.sub(r"```.*?```", " I've got some code for that. ", text, flags=re.S)
    t = re.sub(r"<think>.*?</think>", " ", t, flags=re.S)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)  # markdown link -> its label
    t = re.sub(r"https?://\S+|www\.\S+", "a link", t)
    # list markers. Numbers first: "- 1945. It ended." is a bullet with a year in it
    if len(re.findall(r"^\s*\d+[.)]\s", t, re.M)) > 1:  # just one can be the answer: "1945. It ended in May."
        t = re.sub(r"^\s*\d+[.)]\s+", "", t, flags=re.M)
    t = re.sub(r"^\s*[-*•]\s+", "", t, flags=re.M)
    t = re.sub(r"^\s*#+\s*", "", t, flags=re.M)
    t = re.sub(r"[*_`#|>~]+", "", t)
    # a line without end punctuation (a list item, a heading) becomes its own sentence
    t = re.sub(r"(?<![.!?:,;\s])\s*\n+", ". ", t.strip())
    t = " ".join(t.split())
    parts: list[str] = []
    for p in sentences(t):
        if parts and re.fullmatch(r"\d+[.)]", parts[-1]):  # a number kept above is no sentence by itself
            parts[-1] += f" {p}"
        else:
            parts.append(p)
    if len(parts) > MAX_SENTENCES:
        parts = parts[:MAX_SENTENCES] + ["Want more?"]
    return " ".join(parts)
