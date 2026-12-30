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
    "resume_autonomy": (
        True,
        ["resume autonomy", "you can do things on your own again", "you can do things on your own"],
    ),
    "start_fresh": (False, ["start fresh", "start over", "new conversation", "forget this conversation"]),
    "status": (False, ["are you there", "status", "are you stopped"]),
    "read_rules": (False, ["what are my rules", "what are your rules", "read me my rules"]),
    "whats_waiting": (
        False,
        [
            "whats waiting",
            "whats waiting for me",
            "is anything waiting",
            "is anything waiting for me",
            "any approvals",
        ],
    ),
    "recap": (False, ["what did you do today", "what have you done today", "recap", "give me a recap"]),
    "text_control_on": (
        True,
        [
            "let me control the laptop by text",
            "allow laptop control by text",
            "you can control the laptop from my texts",
        ],
    ),
    "text_control_off": (False, ["stop controlling the laptop by text", "stop laptop control by text"]),
    # what laptop jobs taught him (assistant.py)
    "read_lessons": (False, ["what have you learnt", "what have you learned"]),
    "forget_lessons": (
        False,
        [
            f"forget {w} {v}"
            for w in ("what", "everything")
            for v in (
                "you learnt",
                "you learned",
                "youve learnt",
                "youve learned",
                "you have learnt",
                "you have learned",
            )
        ],
    ),
    # undo doesn't loosen: the inverse action goes through the gate like anything else
    "undo": (False, ["undo that", "undo", "cancel that", "take that back"]),
}

# Answers to the question Ahmad just asked (an approval or a learning offer). Elsewhere they pass through.
# "yes" loosens, so it needs a verified speaker; "no" always works.
REPLIES: dict[str, list[str]] = {
    "yes": [
        "yes",
        "yeah",
        "yep",
        "yup",
        "okay",
        "ok",
        "sure",
        "yes do it",
        "yes go ahead",
        "yeah do it",
        "okay do it",
        "do it",
        "just do it",
        "go ahead",
        "confirm",
    ],
    "no": [
        "no",
        "nope",
        "no thanks",
        "dont",
        "dont do it",
        "no dont",
        "leave it",
        "not now",
        "cancel that",
        "cancel it",
    ],
}

# Rule commands. X is looked up in policy.ALIASES. "allow" and "just" loosen, so they need a verified speaker.
# "just" is "allow" for a known X; with an unknown X it's an ordinary request ("just do the maths").
RULES: dict[str, list[str]] = {
    "ask": [r"always ask me (?:about|before) (.+)", r"always check with me (?:about|before) (.+)"],
    "allow": [
        r"stop asking me (?:about|before) (.+)",
        r"you can (?:do|handle) (.+?) (?:yourself|on your own)",
    ],
    "just": [r"(?:you can )?just (?:do|handle) (.+?)(?: yourself| on your own)?"],
}
_PRONOUN = {"it", "that", "this", "them", "those"}  # "just do it" is a reply, not a rule

# Brain overrides: removed from the utterance; the rest goes to the router.
# "local" is first and wins. There is no local model, so assistant.py turns such a request down unsent.
OVERRIDES = {
    "local": ["do it locally", "use local for this", "use the local model", "keep it local"],
    "claude": ["use claude for this", "ask claude", "use claude"],
    "nim": ["use nim for this", "use nim", "use nvidia"],
}

# A request to work the laptop. The wording decides, before any brain sees it. Narrow on purpose: anything
# else goes to the brains, which tell the owner how to ask.
_COMPUTER = re.compile(
    r"^(?:open|close|launch|click|type|go to|visit|delete|rename|install|uninstall|download) \S"
    r"|^(?:run|copy|move|save|create|make|write)\b.*\b(?:file|folder|program|command|clipboard|notepad)\b"
    r"|\b(?:on|using) (?:the|my) (?:laptop|computer|pc|screen|desktop)\b"
    r"|\b(?:on|using|from|to|off) (?:the|my) (?:android|samsung)(?: phone)?\b"
    r"|\bmy (?:screen|clipboard|downloads|desktop|documents)\b"
    r"|^(?:what(?:s| is)|what windows are) open(?: right)?(?: now)?$"
    r"|^what(?: windows| apps)? do i have open(?: right)?(?: now)?$"
)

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


# Puts a page of the window in front. Handled inline by the server, never by a brain. The whole utterance
# must be one of these (plus "ahmad", "please" and the like), so "the dashboard looks ugly" does not match.
DASHBOARD = [
    "show the dashboard",
    "open the dashboard",
    "pull up the dashboard",
    "bring up the dashboard",
    "show me the dashboard",
    "dashboard",
    "go home",
    "go to home",
    "go to the home screen",
    "show the home screen",
]
_SHOW = ("show", "show me", "open", "go to", "switch to", "bring up", "pull up")
PAGES: dict[str, list[str]] = {
    "dashboard": DASHBOARD,
    "chat": [f"{v} {n}" for v in _SHOW for n in ("chat", "the chat")],
    "details": [f"{v} {n}" for v in _SHOW for n in ("details", "the details")],
    "ahmad": [f"{v} {t}ahmad {n}" for v in _SHOW for t in ("", "the ", "your ") for n in ("tab", "page")],
    # not "open my videos": that is the folder on the laptop
    "reminders": [f"{v} {n}" for v in ("show", "show me") for n in ("reminders", "my reminders")],
    "videos": [f"{v} my videos" for v in ("show", "show me")],
}


def page_asked(text: str) -> str | None:
    n = _plain(text)
    return next((page for page, phrases in PAGES.items() if n in phrases), None)


# A text that makes Ahmad ring the owner (texting.py). Only these small words may stand around the request, so
# "call me a taxi", "call me at 5", "don't call me" and "why did you call me" do not match.
_CALL_ME = re.compile(
    r"(?:(?:hey|hi|hello|yo|oi|eh|ok|okay|ahmad|ahmed|bro|pls|plz|please|can|could|would|will|you|u|ya|just|now"
    r"|i|id|like|want|wan|need|to)\s+)*"
    r"(?:(?:call|ring|phone|dial) me|(?:give|gimme)(?: me)? a (?:call|ring)|(?:call|ring|phone) my phone"
    r"|(?:make|start|place|trigger) (?:a|the) call(?: to me)?)"
    r"(?:\s+(?:back|again|up|now|right|away|rn|asap|quick|quickly|first|pls|plz|please|thanks|bro|lah|la|leh|can"
    r"|on|via|by|through|over|in|my|the|tele|telegram|tg|phone))*"
)


def is_call_me(text: str) -> bool:
    n = _plain(text)
    return n == "call" or bool(_CALL_ME.fullmatch(n))  # "/call" is "call" here


@dataclass
class Command:
    name: str
    loosens: bool


def _plain(text: str) -> str:
    return " ".join(_FILLER.sub(" ", normalise(text)).split())


def match_command(text: str) -> Command | None:
    n = _plain(text)
    for name, (loosens, phrases) in COMMANDS.items():
        if n in phrases:
            return Command(name, loosens)
    return None


def match_reply(text: str) -> str | None:
    n = _plain(text)
    return next((said for said, phrases in REPLIES.items() if n in phrases), None)


def match_rule(text: str) -> tuple[str, str] | None:
    """('ask' | 'allow' | 'just', what the owner called X), or None."""
    n = _plain(text)
    for verb, patterns in RULES.items():
        for p in patterns:
            if (m := re.fullmatch(p, n)) and m[1] not in _PRONOUN:
                return verb, m[1]
    return None


def is_computer(text: str) -> bool:
    return bool(_COMPUTER.search(_plain(text)))


# "my name is X" is kept and goes into every system prompt, so only a few plain words of letters pass. Read
# from the raw text: normalise() strips the accents and apostrophes a name can have.
_NAMING = re.compile(
    r"(?:(?:hey|ok|okay|eh|oi|yo|ahmad|ahmed|please|remember|that)\b[ ,.]*)*"
    r"my name(?: is|['’]?s)[ ,]+(?P<name>.+?)(?:[ ,]+(?:lah|ok|okay|please))*[ .!]*",
    re.I,
)
_NAME_WORD = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*")
# how a remark about a name starts ("my name is not Mat", "my name is on the list"). "an" is left out: An is a
# name. The second set is no part of a name wherever it stands.
_REMARK_STARTS = set(
    "a at correct for from here in it its my no of on or right spelled spelt there to what who with "
    "wrong".split()
)
_NEVER_IN_A_NAME = {"and", "are", "but", "is", "not", "the"}


def match_name(text: str) -> str | None:
    """The name the owner is giving, "" to forget it, or None for an ordinary request."""
    if _plain(text) == "forget my name":
        return ""
    # length first: _NAMING backtracks badly on a long run of spaces, and this runs on the event loop
    if len(text) > 120 or not (m := _NAMING.fullmatch(text.strip())) or len(m["name"]) > 40:
        return None
    words = m["name"].split()
    if not 1 <= len(words) <= 5 or words[0].lower() in _REMARK_STARTS:  # none left would read as "forget"
        return None
    if any(w.lower() in _NEVER_IN_A_NAME or not _NAME_WORD.fullmatch(w) for w in words):
        return None
    return " ".join(w if w in ("bin", "binti", "binte") else w[0].upper() + w[1:] for w in words)


# "remember that I ..." is something the owner wants kept about themselves; it goes with chat turns at the
# laptop to whichever online model answers (assistant.py). "remember to ..." is a task, not one of these.
_FACT = re.compile(
    r"(?:(?:hey|ok|okay|eh|oi|yo|ahmad|ahmed|please|can you|could you)\b[ ,.]*)*"
    r"remember(?:[ ,]+that)?[ ,:]+(?P<fact>(?:i|im|ive|my|we|our)\b.+)",
    re.I,
)
_LIST_FACTS = {
    "what do you know about me",
    "what do you remember about me",
    "what have you remembered about me",
}
_CLEAR_FACTS = {
    "forget everything about me",
    "forget everything you know about me",
    "forget what you know about me",
    "forget what i told you",
}
# something to be done or turned up for: kept as a fact, it would never ring
_TASK = re.compile(
    r"\b(?:have to|has to|need to|got to|gotta|must|today|tonight|tomorrow|later|next week)\b"
    r"|\b(?:got|have) (?:a|an) (?:meeting|appointment|call|class|exam|flight)\b",
    re.I,
)
# a question that turns on who the owner is, unlike "tell me a joke" or "how do I fry rice"
_ABOUT_ME = re.compile(r"\b(?:my|mine|about me|im)\b|(?<!how )\b(?:do|am|did|have|should) i\b|\bi am\b")


def match_fact(text: str) -> tuple[str, str] | None:
    """('add', fact), ('list', ''), ('clear', '') or ('task', '') for what the owner says about themselves."""
    n = _plain(text)
    if n in _LIST_FACTS:
        return "list", ""
    if n in _CLEAR_FACTS:
        return "clear", ""
    said = text.strip()
    if not said.endswith("?") and (m := _FACT.fullmatch(said)):
        fact = m["fact"].rstrip(" .!")
        return ("task", "") if _TASK.search(fact) else ("add", fact)
    return None


def is_about_me(text: str) -> bool:
    return bool(_ABOUT_ME.search(normalise(text)))


_BEFORE = re.compile(r"(?:(?:hey|ok|okay|eh|oi|yo|ahmad|ahmed|please|can you|could you)\b[ ,.]*)*")
_AFTER = re.compile(r"[ ,.!?]*(?:(?:please|thanks|thank you|ahmad|ahmed)\b[ ,.!?]*)*")
_ASKED_ABOUT = re.compile(r"\b(?:i|we|you|to|or|and|should|can|when|not|dont|don't|people)\s*$")


def split_override(text: str) -> tuple[str | None, str]:
    """('claude', 'rest of the request') if the owner forced a brain, else (None, text). Claude and
    NIM only at the start or the end: "how do I use Claude Code" is a question about it."""
    low = text.lower()
    for brain, phrases in OVERRIDES.items():
        for p in phrases:
            m = _phrase_re(p).search(low)
            if (
                m
                and (
                    brain == "local"  # wherever it is said: a mistake there only means that nothing is sent
                    or _BEFORE.fullmatch(low[: m.start()])
                    or (_AFTER.fullmatch(low[m.end() :]) and not _ASKED_ABOUT.search(low[: m.start()]))
                )
            ):
                rest = (text[: m.start()] + text[m.end() :]).strip(" ,.;:-")
                return brain, " ".join(rest.split())
    return None, text
