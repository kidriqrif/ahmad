from datetime import datetime

from ahmad.skills import _spoken_clock
from ahmad.speakable import sentences, speakable


def test_markdown_and_links_become_speech():
    md = "## Plan\n- **Buy** rice\n- see [the map](https://x.sg/m) or https://y.sg\n```py\nx=1\n```"
    assert speakable(md) == "Plan. Buy rice. see the map or a link. I've got some code for that."


def test_thinking_is_never_spoken():
    assert speakable("<think>secret plan</think>Sure.") == "Sure."


def test_long_answers_are_cut_and_offer_more():
    assert speakable("One. Two. Three. Four.") == "One. Two. Three. Four."
    assert speakable("One. Two. Three. Four. Five.") == "One. Two. Three. Four. Want more?"


def test_titles_and_times_dont_end_sentences():
    assert sentences("Meet Dr. Tan at 3 p.m. today. Bring the forms.") == [
        "Meet Dr. Tan at 3 p.m. today.",
        "Bring the forms.",
    ]
    assert sentences("It's 3 p.m. Bring an umbrella.") == ["It's 3 p.m.", "Bring an umbrella."]
    # a lowercase start alone doesn't glue sentences together, so long answers are still cut
    assert speakable("one. two. three. four. five.") == "one. two. three. four. Want more?"


def test_clock():
    d = datetime(2026, 11, 30)
    times = ((0, 0), (12, 0), (19, 30), (7, 0), (6, 40), (0, 30), (15, 5), (23, 0))
    assert [_spoken_clock(d.replace(hour=h, minute=m)) for h, m in times] == [
        "midnight",
        "noon",
        "7:30 in the evening",
        "7 in the morning",
        "6:40 in the morning",
        "12:30 in the morning",
        "3:05 in the afternoon",
        "11 in the evening",
    ]
