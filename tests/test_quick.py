"""Volume, media keys and locking: matched by wording alone, run as one fixed program."""

import re

import pytest

from ahmad import intents, quick
from ahmad.computer import plain


def keys(said):
    """The key codes the program for `said` presses, in order, one per press."""
    out = []
    script = quick.match(plain(said)).argv[-1]
    for n, code in re.findall(r"1\.\.(\d+)\|%\{\$w\.SendKeys\(\[char\](\d+)\)\}", script):
        out += [int(code)] * int(n)
    return out


@pytest.mark.parametrize(
    "said, code, times",
    [
        ("turn the volume up", quick.VOLUME_UP, quick.NUDGE),
        ("Turn up the volume.", quick.VOLUME_UP, quick.NUDGE),
        ("louder", quick.VOLUME_UP, quick.NUDGE),
        ("make it louder", quick.VOLUME_UP, quick.NUDGE),
        ("volume down", quick.VOLUME_DOWN, quick.NUDGE),
        ("a bit quieter", quick.VOLUME_DOWN, quick.NUDGE),
        ("turn it down", quick.VOLUME_DOWN, quick.NUDGE),
        ("mute", quick.MUTE, 1),
        ("unmute the sound", quick.MUTE, 1),
        ("pause", quick.PLAY_PAUSE, 1),
        ("resume the music", quick.PLAY_PAUSE, 1),
        ("pause the video", quick.PLAY_PAUSE, 1),
        ("skip", quick.NEXT, 1),
        ("next song", quick.NEXT, 1),
        ("play the previous track", quick.PREVIOUS, 1),
    ],
)
def test_a_key_request_presses_that_key(said, code, times):
    assert keys(said) == [code] * times


@pytest.mark.parametrize("said, level", [("set the volume to 30 percent", 30), ("volume to 100%", 100)])
def test_a_level_goes_all_the_way_down_then_up(said, level):
    assert keys(said) == [quick.VOLUME_DOWN] * 50 + [quick.VOLUME_UP] * (level // quick.STEP)


def test_zero_percent_presses_no_up_key_at_all():
    assert keys("volume to 0 percent") == [quick.VOLUME_DOWN] * 50


def test_over_a_hundred_percent_is_a_hundred():
    assert keys("volume to 900 percent") == keys("volume to 100 percent")


def test_lock_runs_the_windows_call_and_says_so():
    q = quick.match("lock my laptop")
    assert q.argv == ["rundll32.exe", "user32.dll,LockWorkStation"] and q.said == "Locking the laptop."


@pytest.mark.parametrize(
    "said",
    [
        "play some jazz",  # a brain's to answer
        "play",
        "next",
        "lock",
        "volume",
        "what is the volume",
        "turn the volume up and open notepad",
        "turn the volume up to eleven",
        "mute the neighbours",
        "lock my account",
        "skip the meeting",
        "resume",  # the command that lifts a halt
    ],
)
def test_anything_else_is_left_alone(said):
    assert quick.match(said) is None


def test_the_program_has_nothing_the_owner_said_in_it():
    for said in ("volume to 40 percent", "louder", "mute", "pause", "skip", "lock my pc"):
        assert '"' not in " ".join(quick.match(said).argv)


@pytest.mark.parametrize(
    "said",
    ["turn the volume up", "volume down", "mute", "pause", "skip", "lock my laptop", "volume to 50 percent"],
)
def test_no_request_is_a_stop_word_or_a_command_or_an_answer(said):
    """These are checked before everything else, so a request must never also be one of them."""
    assert not intents.is_kill(said)
    assert intents.match_command(said) is None and intents.match_reply(said) is None
    assert intents.match_rule(said) is None and intents.match_name(said) is None
    assert intents.match_fact(said) is None


def test_the_lead_in_comes_off_first():
    assert quick.match(plain("Hey Ahmad, please turn the volume up.")) is not None
