"""Ahmad's icon in the system tray, with Windows' own calls through ctypes. A click opens the window; a right
click offers Open and Quit. It has its own thread and hidden window and only ever calls `on_pick("open")` or
`on_pick("quit")`, on that thread. See spec/SPEC-window.md."""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes as w

from ahmad import hud
from ahmad.core import win32

CLASS = "AhmadTray"  # also how a second start finds the window that is already running
ICON, PICK, QUIT = 0x8001, 0x8002, 0x8003  # our messages: the icon was clicked, open the window, go away
ADD, DELETE = 0, 2  # NIM_*
CHOICES = {1: "open", 2: "quit"}

_PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class _Class(ctypes.Structure):
    _fields_ = [
        ("style", w.UINT), ("proc", _PROC), ("cls_extra", ctypes.c_int), ("wnd_extra", ctypes.c_int),
        ("instance", w.HINSTANCE), ("icon", w.HICON), ("cursor", w.HANDLE), ("background", w.HBRUSH),
        ("menu", w.LPCWSTR), ("name", w.LPCWSTR),
    ]  # fmt: skip


class _Icon(ctypes.Structure):  # NOTIFYICONDATAW
    _fields_ = [
        ("size", w.DWORD), ("window", w.HWND), ("id", w.UINT), ("flags", w.UINT), ("message", w.UINT),
        ("icon", w.HICON), ("tip", w.WCHAR * 128), ("state", w.DWORD), ("state_mask", w.DWORD),
        ("info", w.WCHAR * 256), ("version", w.UINT), ("info_title", w.WCHAR * 64), ("info_flags", w.DWORD),
        ("guid", ctypes.c_byte * 16), ("balloon", w.HICON),
    ]  # fmt: skip


_api = win32.api
_user, _shell = ctypes.WinDLL("user32"), ctypes.WinDLL("shell32")
_register = _api(_user, "RegisterClassW", w.ATOM, ctypes.POINTER(_Class))
_unregister = _api(_user, "UnregisterClassW", w.BOOL, w.LPCWSTR, w.HINSTANCE)
_create = _api(
    _user, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID,
)  # fmt: skip
_destroy = _api(_user, "DestroyWindow", w.BOOL, w.HWND)
_default = _api(_user, "DefWindowProcW", ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
_get = _api(_user, "GetMessageW", w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
_dispatch = _api(_user, "DispatchMessageW", ctypes.c_ssize_t, ctypes.POINTER(w.MSG))
_post = _api(_user, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
_post_quit = _api(_user, "PostQuitMessage", None, ctypes.c_int)
_find = _api(_user, "FindWindowW", w.HWND, w.LPCWSTR, w.LPCWSTR)
_broadcast = _api(_user, "RegisterWindowMessageW", w.UINT, w.LPCWSTR)
_front = _api(_user, "SetForegroundWindow", w.BOOL, w.HWND)
_cursor = _api(_user, "GetCursorPos", w.BOOL, ctypes.POINTER(w.POINT))
_menu = _api(_user, "CreatePopupMenu", w.HMENU)
_append = _api(_user, "AppendMenuW", w.BOOL, w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR)
_track = _api(
    _user, "TrackPopupMenu", ctypes.c_int, w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND,
    w.LPVOID,
)  # fmt: skip
_destroy_menu = _api(_user, "DestroyMenu", w.BOOL, w.HMENU)
_metric = _api(_user, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
_load = _api(
    _user, "LoadImageW", w.HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT
)
_destroy_icon = _api(_user, "DestroyIcon", w.BOOL, w.HICON)
_notify = _api(_shell, "Shell_NotifyIconW", w.BOOL, w.DWORD, ctypes.POINTER(_Icon))


def wake() -> bool:
    """Open the window of an Ahmad that is already running. False if there is none."""
    window = _find(CLASS, None)
    return bool(window and _post(window, PICK, 0, 0))


class Tray:
    def __init__(self, tip: str, on_pick):
        self.tip, self.on_pick = tip, on_pick
        self.shown = False  # whether Windows has taken the icon: without it, nothing may hide behind it
        self.window = None
        ready = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(ready,), daemon=True)
        self.thread.start()
        ready.wait(5)

    def stop(self) -> None:
        if self.window:
            _post(self.window, QUIT, 0, 0)
            self.thread.join(2)

    def _run(self, ready: threading.Event) -> None:
        # Explorer says this to every top window when it (re)starts, and by then it has forgotten the icon. At
        # sign-in this program can also be up before the taskbar.
        self.taskbar = _broadcast("TaskbarCreated")
        proc = _PROC(self._on_message)  # held here for as long as the window lives
        _register(ctypes.byref(_Class(proc=proc, name=CLASS)))
        self.window = _create(0, CLASS, self.tip, 0, 0, 0, 0, 0, None, None, None, None)  # never made visible
        if self.window:
            icon = _load(None, str(hud.ICON), 1, _metric(49), _metric(50), 0x10)  # small, from a file
            self.data = _Icon(
                size=ctypes.sizeof(_Icon),
                window=self.window,
                id=1,
                flags=7,
                message=ICON,
                icon=icon,
                tip=self.tip,
            )  # flags: message, icon and tip
            self.shown = bool(_notify(ADD, ctypes.byref(self.data)))
        ready.set()
        if not self.window:
            return
        msg = w.MSG()
        while _get(ctypes.byref(msg), None, 0, 0) > 0:
            _dispatch(ctypes.byref(msg))
        _destroy_icon(icon)
        _unregister(CLASS, None)

    def _on_message(self, window, message, wparam, lparam) -> int:
        if message == ICON:
            if lparam == 0x0202:  # the left button came up
                self.on_pick("open")
            elif lparam == 0x0205:  # the right one
                if picked := CHOICES.get(self._ask(window)):
                    self.on_pick(picked)
        elif message == PICK:
            self.on_pick("open")
        elif message == QUIT:
            _notify(DELETE, ctypes.byref(self.data))
            self.shown = False
            _destroy(window)
            _post_quit(0)
        elif message == self.taskbar:
            _notify(DELETE, ctypes.byref(self.data))  # if it is still there after all, adding it would fail
            self.shown = bool(_notify(ADD, ctypes.byref(self.data)))
            if not self.shown:
                self.on_pick("open")  # nothing else could bring a hidden window back
        else:
            return _default(window, message, wparam, lparam)
        return 0

    def _ask(self, window) -> int:
        """The menu, at the pointer. 0 when the owner clicks elsewhere."""
        menu, at = _menu(), w.POINT()
        _append(menu, 0, 1, "Open Ahmad")
        _append(menu, 0, 2, "Quit")
        _cursor(ctypes.byref(at))
        _front(window)  # or the menu would stay open after a click elsewhere
        picked = _track(menu, 0x0100 | 0x0020, at.x, at.y, 0, window, None)  # return the choice; open upwards
        _destroy_menu(menu)
        return picked
