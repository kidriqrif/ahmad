import time

import pytest

from ahmad.hands.rules import SECRET_LINE


@pytest.mark.parametrize(
    ("line", "hidden"),
    [
        ("KEY=abc", True),
        ("  export MY_API_KEY_2 = abc", True),
        ("\ufeffDB_PASSWORD=x", True),
        ("KEY=", False),
        ("COLOUR=blue", False),
        ("the KEY=abc", False),
    ],
)
def test_which_lines_hold_a_key(line, hidden):
    assert bool(SECRET_LINE.match(line)) is hidden


def test_a_very_long_line_costs_no_more_than_its_length():
    started = time.perf_counter()
    assert not SECRET_LINE.match("KEY" * 30_000)
    assert time.perf_counter() - started < 0.5
