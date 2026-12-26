from datetime import datetime

import pytest

from ahmad.skills import _spoken_clock
from ahmad.speakable import chunks, sentences, speakable, without_long_numbers


def test_markdown_and_links_become_speech():
    md = "## Plan\n- **Buy** rice\n- see [the map](https://x.sg/m) or https://y.sg\n```py\nx=1\n```"
    assert speakable(md) == "Plan. Buy rice. see the map or a link. I've got some code for that."


def test_thinking_is_never_spoken():
    assert speakable("<think>secret plan</think>Sure.") == "Sure."


def test_a_long_sentence_is_cut_at_its_pauses_for_the_voice():
    long = "You have a chart window, a mail inbox, an untitled note, the downloads folder and a music player."
    parts = chunks(long)
    assert len(parts) == 2 and " ".join(parts) == long and len(parts[0]) < 50
    assert chunks("Sure, done. It is 10:30 now.") == ["Sure, done.", "It is 10:30 now."]
    windows = (
        "You have these open: Charts - Trading Terminal; Inbox - Mail; Downloads - File Explorer; Music."
    )
    assert chunks(windows) == [
        "You have these open: Charts - Trading Terminal;",
        "Inbox - Mail; Downloads - File Explorer; Music.",
    ]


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
    assert [_spoken_clock(d.replace(hour=h, minute=m)) for h, m in ((0, 0), (12, 0), (19, 30), (7, 0))] == [
        "midnight",
        "noon",
        "7:30 p.m.",
        "7 a.m.",
    ]


@pytest.mark.parametrize(
    "shown, said",
    [
        ("5551234 - Demo-Server: Demo Account", "a number - Demo-Server: Demo Account"),
        ("card 4111 1111 1111 1111", "card a number"),
        ("call 012-345 6789 now", "call a number now"),
        ("Account no.5551234.", "Account no.a number."),
        ("card 4111\u00a01111\u00a01111\u00a01111", "card a number"),
    ],
)
def test_long_numbers_are_not_said(shown, said):
    assert without_long_numbers(shown) == said


def test_short_numbers_and_decimals_stay():
    text = "EURUSD,H1; Document 3; 2026-12-13 12:30; 4096 rows; 1.08452; 100000.50; 123 456 789.01"
    assert without_long_numbers(text) == text


def test_a_piece_with_nothing_to_say_is_not_given_to_the_voice():
    assert chunks("Done.\n\n---") == ["Done."] and chunks("...") == []


def test_an_answer_that_is_a_number_is_not_taken_for_a_list():
    assert speakable("1945. It ended in September.") == "1945. It ended in September."
    assert speakable("1. Rice\n2. Eggs") == "Rice. Eggs"


def test_a_number_kept_at_the_start_is_not_counted_as_a_sentence():
    four = "1. Rice is cheap. Eggs are fresh. Milk is cold. Bread is warm."
    assert speakable(four) == four
    assert (
        speakable("- 1945. It ended.\n- 1950. A new one began.") == "1945. It ended. 1950. A new one began."
    )
