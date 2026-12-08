"""The talk key: a system-wide Windows hotkey, held by a thread of its own."""

from __future__ import annotations

import ctypes
import threading
from collections.abc import Callable
from ctypes import wintypes as wt

TALK_KEY = "win+alt+a"
_MODIFIERS = {"alt": 0x1, "ctrl": 0x2, "shift": 0x4, "win": 0x8}
_NO_REPEAT = 0x4000  # holding the key down is one press
_WM_QUIT, _WM_HOTKEY = 0x12, 0x312
_ALREADY_REGISTERED = 1409
_ID = 1

_user = ctypes.WinDLL("user32", use_last_error=True)
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_user.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
_user.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
_user.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
_user.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
_user.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]


class HotkeyTaken(OSError):
    pass


def parse(spec: str) -> tuple[int, int]:
    """'win+alt+a' -> (modifier flags, virtual key code). A modifier is required, except for 'home'."""
    *mods, key = [p.strip() for p in spec.lower().split("+")]
    if (not mods and key != "home") or any(m not in _MODIFIERS for m in mods):
        raise ValueError(f"{spec!r}: use one or more of {', '.join(_MODIFIERS)} and a key, like {TALK_KEY}")
    if len(key) == 1 and key.isascii() and key.isalnum():
        code = ord(key.upper())
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        code = 0x70 + int(key[1:]) - 1
    elif key == "space":
        code = 0x20
    elif key == "home":
        code = 0x24  # the only key that works alone: it takes the Home key from every program
    else:
        raise ValueError(f"{spec!r}: the key must be a letter, a digit, f1 to f24, space or home")
    return sum({_MODIFIERS[m] for m in mods}), code


class Hotkey:
    """Holds the hotkey while the `with` block runs. `on_press` is called on the hotkey's thread."""

    def __init__(self, spec: str, on_press: Callable[[], None]):
        self.spec, self.on_press = spec, on_press
        self.mods, self.code = parse(spec)
        self.thread_id = 0
        self.error = 0

    def __enter__(self) -> Hotkey:
        ready = threading.Event()
        self.thread = threading.Thread(target=self._listen, args=(ready,), daemon=True, name="hotkey")
        self.thread.start()
        ready.wait()
        if self.error:
            self.thread.join()
            if self.error == _ALREADY_REGISTERED:
                raise HotkeyTaken(f"{self.spec} is already taken")
            raise ctypes.WinError(self.error)
        return self

    def __exit__(self, *exc) -> None:
        _user.PostThreadMessageW(self.thread_id, _WM_QUIT, 0, 0)
        self.thread.join(timeout=2)

    def press(self) -> None:
        """What Windows does when the keys go down. Tests use it, so they never type anything."""
        _user.PostThreadMessageW(self.thread_id, _WM_HOTKEY, _ID, 0)

    def _listen(self, ready: threading.Event) -> None:
        msg = wt.MSG()
        _user.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # gives this thread its message queue
        self.thread_id = _kernel.GetCurrentThreadId()
        if not _user.RegisterHotKey(None, _ID, self.mods | _NO_REPEAT, self.code):
            self.error = ctypes.get_last_error()
            ready.set()
            return
        ready.set()
        try:
            while _user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == _WM_HOTKEY:
                    self.on_press()
        finally:
            _user.UnregisterHotKey(None, _ID)
