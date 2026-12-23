"""The tray icon. Everything is real but the icon itself, so nothing shows up in anybody's tray."""

import queue
import time

import pytest

from ahmad import hud, tray


@pytest.fixture
def icons(monkeypatch):
    """What the taskbar was told. The class name is its own, so a real Ahmad here is left alone."""
    told = []
    monkeypatch.setattr(tray, "CLASS", "AhmadTrayTest")
    monkeypatch.setattr(tray, "_notify", lambda what, data: told.append(what) or 1)
    return told


def test_a_click_a_menu_choice_and_a_second_start_reach_the_window(icons, monkeypatch):
    assert not tray.wake()  # nothing is running
    picks = queue.Queue()
    t = tray.Tray("Ahmad", picks.put)
    try:
        assert t.shown and icons == [tray.ADD]
        tray._post(t.window, tray.ICON, 1, 0x0202)
        assert picks.get(timeout=3) == "open"
        assert tray.wake() and picks.get(timeout=3) == "open"
        for choice, expected in ((0, None), (1, "open"), (2, "quit")):
            monkeypatch.setattr(t, "_ask", lambda window, c=choice: c)
            tray._post(t.window, tray.ICON, 1, 0x0205)
            if expected:
                assert picks.get(timeout=3) == expected
            else:
                time.sleep(0.2)
                assert picks.empty()  # a click beside the menu is no choice
        tray._post(t.window, t.taskbar, 0, 0)  # Explorer started again
        tray._post(t.window, tray.PICK, 0, 0)
        assert picks.get(timeout=3) == "open" and icons == [tray.ADD, tray.DELETE, tray.ADD]
    finally:
        t.stop()
    assert icons[-1] == tray.DELETE and not t.shown and not t.thread.is_alive()
    assert not tray.wake()


def test_an_icon_windows_does_not_take_is_known(icons, monkeypatch):
    monkeypatch.setattr(tray, "_notify", lambda what, data: 0)
    t = tray.Tray("Ahmad", lambda what: None)
    assert not t.shown  # so the window goes to the taskbar instead
    t.stop()


def test_the_icon_file_loads_at_the_sizes_windows_asks_for():
    for size in (16, 20, 24, 32, 48):
        icon = tray._load(None, str(hud.ICON), 1, size, size, 0x10)
        assert icon and tray._destroy_icon(icon), size


def test_a_window_whose_icon_explorer_does_not_take_back_comes_up(icons, monkeypatch):
    picks = queue.Queue()
    t = tray.Tray("Ahmad", picks.put)
    monkeypatch.setattr(tray, "_notify", lambda what, data: 0)
    tray._post(t.window, t.taskbar, 0, 0)
    assert picks.get(timeout=3) == "open" and not t.shown
    t.stop()
