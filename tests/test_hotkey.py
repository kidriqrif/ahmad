"""The real Win32 hotkey, on a combination nobody uses. The press is posted to the hotkey's own thread, so
no keys are typed."""

import threading

import pytest

from ahmad.voice import hotkey

SPARE = "ctrl+alt+shift+f23"


def test_parse():
    assert hotkey.parse("Win+Alt+A") == (0x8 | 0x1, ord("A"))
    assert hotkey.parse("ctrl + shift + f24") == (0x2 | 0x4, 0x87)
    assert hotkey.parse("ctrl+space") == (0x2, 0x20)
    assert hotkey.parse("Home") == (0, 0x24)  # alone, as the owner asked
    assert hotkey.parse("ctrl+home") == (0x2, 0x24)
    for bad in ("a", "f5", "space", "super+a", "alt+", "alt+f25", "alt+enter", ""):
        with pytest.raises(ValueError):
            hotkey.parse(bad)


def test_a_press_calls_back_and_the_key_is_held_by_one_listener_only():
    pressed = threading.Event()
    with hotkey.Hotkey(SPARE, pressed.set) as key:
        with pytest.raises(hotkey.HotkeyTaken):  # a second ahmad-voice finds out here
            hotkey.Hotkey(SPARE, pressed.set).__enter__()
        key.press()
        assert pressed.wait(2)
    with hotkey.Hotkey(SPARE, pressed.set):  # released on the way out
        pass
