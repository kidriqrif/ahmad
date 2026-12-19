"""Laptop requests that need no model: volume, media keys and locking the screen.

The wording alone decides (nothing else is guessed), and each one runs as one fixed program through hands'
act.shell, so it is as quick as hands is and adds no new kind of action. See spec/SPEC-ahmad-hands.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# WScript.Shell SendKeys turns these characters into the keyboard's own volume and media keys
VOLUME_DOWN, VOLUME_UP, MUTE, NEXT, PREVIOUS, PLAY_PAUSE = 174, 175, 173, 176, 177, 179
STEP = 2  # percent of volume that one key press moves, as Windows counts it
NUDGE = 5  # presses for "louder" and "quieter": 10 percent

DONE = "Done."
NOT_DONE = "That didn't work."


@dataclass(frozen=True)
class Quick:
    argv: list[str]
    said: str


def _keys(*presses: tuple[int, int]) -> list[str]:
    """PowerShell that presses each key (code, times) in turn. It has no quotes to get wrong."""
    # a count of 0 is left out: 1..0 counts down, and would press twice
    script = "$w=New-Object -ComObject WScript.Shell;" + ";".join(
        f"1..{n}|%{{$w.SendKeys([char]{code})}}" for code, n in presses if n
    )
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]


_VOL = r"(?:the )?(?:volume|sound)"
_MEDIA = r"(?:the )?(?:music|song|video|track|playback|media)"
_TRACK = r"(?:song|track)"
_MORE = rf"turn {_VOL} up|turn up {_VOL}|(?:raise|increase) {_VOL}|{_VOL} up|turn (?:it|that) up"
_LESS = (
    rf"turn {_VOL} down|turn down {_VOL}|(?:lower|decrease|reduce) {_VOL}|{_VOL} down|turn (?:it|that) down"
)
# whole requests only: "play some jazz" and "next" on its own are for somebody else to answer
_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(pattern, re.I), name)
    for pattern, name in [
        (rf"{_MORE}|(?:make it |a bit |a little )?louder", "up"),
        (rf"{_LESS}|(?:make it |a bit |a little )?(?:quieter|softer)", "down"),
        (rf"(?:(?:set|turn|put) )?{_VOL} (?:to|at) (?P<percent>\d{{1,3}}) ?(?:percent|%)?", "set"),
        (r"(?:un)?mute(?: (?:the )?(?:volume|sound|audio|laptop|computer|pc))?", "mute"),
        (rf"pause|unpause|(?:play|pause|resume) {_MEDIA}", "play_pause"),
        (rf"skip(?: (?:the |this )?{_TRACK})?|(?:play )?(?:the )?next {_TRACK}", "next"),
        (rf"(?:play )?(?:the )?(?:previous|last) {_TRACK}|go back (?:a |one )?{_TRACK}", "previous"),
        (r"lock (?:my |the )?(?:laptop|computer|pc|screen)", "lock"),
    ]
]


def match(said: str) -> Quick | None:
    """What to run for a whole request such as "turn the volume down", or None. `said` has its lead-in and
    full stop already taken off (computer.plain)."""
    found = next(((m, name) for pattern, name in _PATTERNS if (m := pattern.fullmatch(said))), None)
    if found is None:
        return None
    m, name = found
    if name == "up":
        return Quick(_keys((VOLUME_UP, NUDGE)), DONE)
    if name == "down":
        return Quick(_keys((VOLUME_DOWN, NUDGE)), DONE)
    if name == "set":
        # there is no key that sets it: all the way down, then up to the asked-for level
        percent = min(int(m["percent"]), 100)
        return Quick(_keys((VOLUME_DOWN, 100 // STEP), (VOLUME_UP, percent // STEP)), DONE)
    if name == "mute":
        return Quick(_keys((MUTE, 1)), DONE)
    if name == "lock":
        return Quick(["rundll32.exe", "user32.dll,LockWorkStation"], "Locking the laptop.")
    code = {"play_pause": PLAY_PAUSE, "next": NEXT, "previous": PREVIOUS}[name]
    return Quick(_keys((code, 1)), DONE)
