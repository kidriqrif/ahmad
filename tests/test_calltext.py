"""The fixed lines Ahmad says on a call: the table and its safety against an echo."""

import re
import subprocess
import sys

import pytest

from ahmad import assistant, intents
from ahmad.core import calltext

KEYS = set(
    (
        "alert_urgent alert_calm hello sorted on_it still_on_it result_later text_later no_stop"
        " didnt_catch goodbye"
    ).split()
)


def test_the_table_has_exactly_the_lines_of_the_contract():
    assert set(calltext.LINES) == KEYS  # a new line needs the owner's say-so (spec section 8), so a new test


def test_on_it_matches_the_assistant():
    assert calltext.line("on_it") == assistant.ON_IT


def test_the_new_lines_say_what_the_spec_says():
    assert calltext.line("didnt_catch") == "Sorry, I didn't catch that."
    assert calltext.line("goodbye") == "Goodbye."


@pytest.mark.parametrize(("key", "words"), calltext.LINES.items())
def test_templates_do_not_match_any_intent(key, words):
    """If the owner's speaker plays Ahmad's voice back, the transcript could be one of these lines (or one of
    its sentences). It must never read as a kill phrase, a yes or no, or any other command."""
    sentences = [words, *re.split(r"(?<=[.!?])\s+", words)]
    for said in sentences:
        assert not intents.is_kill(said), (key, said)
        assert intents.match_reply(said) is None, (key, said)
        assert intents.match_command(said) is None, (key, said)
        assert intents.match_rule(said) is None, (key, said)


def test_the_echo_check_does_catch_a_line_that_would_match():
    # the check above is not vacuous: these are what a line must never be
    for words in ("No.", "Yes", "Go ahead.", "Stop everything.", "Please stop all of it."):
        assert intents.is_kill(words) or intents.match_reply(words), words


def test_every_key_is_plain_text_without_digits_or_names():
    for key, words in calltext.LINES.items():
        assert re.fullmatch(r"[A-Za-z][A-Za-z ,.'!?]*", words), key  # letters and plain punctuation only
        assert not re.search(r"\d|@|/|:|https?|www|\.com", words), key  # no number, time, address or link
        assert words == words.strip() and "  " not in words and "\n" not in words, key
        # a capital letter only starts a sentence, or is "I": there is no name in a line
        for sentence in re.split(r"(?<=[.!?])\s+", words):
            for word in sentence.split()[1:]:
                # "Ahmad." is the one name: the opening lines say who is calling
                own = r"I(?:'(?:ve|m|ll|d))?[,.]?|Ahmad\."
                assert word == word.lower() or re.fullmatch(own, word), (key, word)


def test_unknown_key_raises():
    for key in ("", "nope", "Goodbye", "alert_urgent ", None):
        with pytest.raises(KeyError):
            calltext.line(key)


def test_opening_key_follows_urgent():
    assert calltext.opening_key(True) == "alert_urgent"
    assert calltext.opening_key(False) == "alert_calm"


def test_the_module_imports_only_the_standard_library():
    code = (
        "import sys; before = set(sys.modules); import ahmad.core.calltext; "
        "new = {m.split('.')[0] for m in set(sys.modules) - before}; "
        "new -= set(sys.stdlib_module_names) | {'ahmad'}; "
        "assert not new, sorted(new)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603 - fixed code, our interpreter
