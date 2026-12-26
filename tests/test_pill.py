"""The pill at the top of the screen (ahmad/pill.py)."""

import ctypes
import time
import tkinter as tk
from datetime import UTC, datetime, timedelta

import pytest

from ahmad import hud, pill

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)


def data(*reminders, working=False, at=NOW):
    due = [{"due": (at + timedelta(seconds=s)).isoformat(), "text": t} for t, s in reminders]
    return {"core": {"working": working}, "reminders": due}


@pytest.mark.parametrize(
    ("alerts", "given", "want"),
    [
        ([], None, []),
        ([], {"core": {}, "reminders": []}, []),  # an older background service does not say if he works
        (["a", "b", "c"], None, [("c", "+2")]),
        (["a"], data(working=True), [("a", ""), (pill.WORKING, "")]),
        ([], data(("Your 5 minute timer is done.", 272)), [("5 minute timer", "4:32")]),
        ([], data(("Your 2 hour timer is done.", 7205)), [("2 hour timer", "2:00:05")]),
        ([], data(("call mum", 601), ("tea", 600)), [("tea", "10:00")]),  # a reminder only when it is near
        ([], data(("Your 5 minute timer is done.", 0)), []),
    ],
)
def test_what_the_pill_could_show(alerts, given, want):
    assert [(text, extra) for _, text, extra in pill.candidates(alerts, given, NOW)] == want


@pytest.fixture(scope="module")
def tk_root():
    """One Tk for the whole module: making several in a row sometimes fails to find init.tcl."""
    try:
        root = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"no Tk on this machine: {e}")
    root.withdraw()
    hud.setup(root)
    yield root
    root.destroy()


@pytest.fixture
def shown(tk_root, monkeypatch):
    busy = [False]
    monkeypatch.setattr(pill, "covered", lambda: busy[0])
    opened = []
    p = pill.Pill(tk_root, opened.append)
    yield p, busy, opened
    p.top.destroy()


def press(p, x, later=5000):
    """`later` is how many milliseconds after the press before; a double click is under half a second."""
    press.at = getattr(press, "at", 0) + later
    p.top.update()
    p.c.event_generate("<Button-1>", x=x, y=20, time=press.at)


def test_the_cross_puts_one_thing_away_and_a_new_one_shows(shown):
    p, _, opened = shown
    p.update(data(working=True), False)
    assert p.shown[0] == "work"
    press(p, pill.WIDE - 10)
    p.update(data(working=True), False)
    assert p.shown is None and not opened
    p.update(data(), False)  # that work is over
    p.update(data(working=True), False)
    assert p.shown[0] == "work"
    p.alerts += ["one", "two"]
    p.update(data(), False)
    press(p, pill.WIDE - 10)
    p.update(data(), False)  # the next one is already on show
    press(p, pill.WIDE - 10, later=200)  # a double click puts one away, not two
    p.alerts.append("three")  # comes right after the cross
    p.update(data(), False)
    assert p.shown == ("alert", "three", "+1") and p.alerts == ["one", "three"]
    press(p, 50)
    assert opened == ["alert"] and not p.alerts


def test_what_was_put_away_stays_away_when_core_misses_one_answer(shown):
    p, *_ = shown
    timer = data(("Your 5 minute timer is done.", 200), at=datetime.now(UTC))
    p.update(timer, False)
    press(p, pill.WIDE - 10)
    p.update(None, False)
    p.update(data(), False)  # core lists only the next five
    p.update(timer, False)
    assert p.shown is None


def test_a_click_does_not_take_the_focus(shown):
    p, *_ = shown
    p.alerts.append("x" * 20_000)  # and a very long text does not hold the window up
    began = time.monotonic()
    p.update(None, False)
    assert time.monotonic() - began < 5
    p.top.update()
    user = ctypes.windll.user32
    assert user.GetWindowLongW(user.GetAncestor(p.top.winfo_id(), 2), -20) & 0x08000000  # WS_EX_NOACTIVATE


def test_an_alert_waits_while_a_game_has_the_screen(shown):
    p, busy, _ = shown
    busy[0] = True
    p.alerts.append("call mum")
    p.update(None, False)
    assert p.shown is None and not p.top.winfo_viewable()
    busy[0] = False
    p.update(None, False)
    p.top.update()
    assert p.shown[1] == "call mum" and p.top.winfo_viewable()


def test_long_text_takes_two_lines_and_the_clock_moves_on(shown):
    p, *_ = shown
    p.alerts.append("call the dentist about Friday " * 10)
    p.update(None, False)
    p.top.update()
    assert p.top.winfo_height() == pill.LINE + 22
    p.alerts.clear()
    at = datetime.now(UTC)
    p.update(data(("Your 5 minute timer is done.", 200), at=at), False)
    first = p.c.itemcget("extra", "text")
    p.update(data(("Your 5 minute timer is done.", 100), at=at), False)
    assert first.startswith("3:") and p.c.itemcget("extra", "text").startswith("1:")
