"""The real Windows desktop: UI Automation (comtypes), windows, the clipboard, the Recycle Bin, programs and
real input. Nothing here decides anything: kinds.py and rules.py do. Tests use a fake in its place."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import os
import re
import shutil
import subprocess  # noqa: S404 (running programs is one of the things hands does)
import sys
import threading
import time
import winreg
from dataclasses import dataclass, field
from pathlib import Path

from ahmad.core import win32

OWN_TITLE = "AHMAD"  # the chat window's title (window.TITLE; importing that here would pull in Tk)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
ntdll = ctypes.WinDLL("ntdll")

MAX_ELEMENTS = 600
MAX_DEPTH = 40
MAX_DOCUMENTS = 3
MAX_DOCUMENT = 4000  # characters of one document, kept by kinds.py up to its own limit
MAX_OUTPUT = 20000
ROLES = {
    50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link", 50007: "listitem",
    50008: "list", 50011: "menuitem", 50013: "radio", 50019: "tab", 50020: "text", 50024: "treeitem",
    50026: "group", 50030: "document", 50031: "splitbutton", 50032: "window", 50033: "pane",
}  # fmt: skip
# what people call a program, when its file is called something else
NAMES = {
    "calculator": "calc", "file explorer": "explorer", "files": "explorer", "task manager": "taskmgr",
    "paint": "mspaint", "edge": "msedge", "browser": "chrome", "word": "winword", "terminal": "wt",
    "command prompt": "cmd", "settings": "ms-settings:",
}  # fmt: skip
# sites said by name; they open in Chrome like any web address
SITES = {
    "gmail": "https://mail.google.com", "email": "https://mail.google.com", "mail": "https://mail.google.com",
    "inbox": "https://mail.google.com", "support email": "https://mail.google.com",
    "support inbox": "https://mail.google.com", "support gmail": "https://mail.google.com",
    "youtube": "https://www.youtube.com", "google": "https://www.google.com",
    "tiktok": "https://www.tiktok.com", "instagram": "https://www.instagram.com",
}  # fmt: skip
FOLDERS = ("downloads", "documents", "desktop", "pictures", "music", "videos")
_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]+://|mailto:|ms-settings:|about:|edge:|chrome:)", re.I)
_WEB = re.compile(r"^https?://[^\s\"]+$", re.I)  # no space or quote: nothing can ride along as a Chrome flag
_DOMAIN = re.compile(
    r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.(com|org|net|sg|io|co|edu|gov|ai|app|dev|me|uk|my)(/\S*)?$", re.I
)


@dataclass
class Window:
    handle: int
    title: str
    program: str


@dataclass
class Element:
    role: str
    name: str
    auto_id: str = ""
    value: str = ""
    password: bool = False
    where: str = ""  # the names of the dialogs and panes around it
    can: tuple[str, ...] = ()
    ref: object = field(default=None, repr=False)  # the live UI Automation element


def _api(dll, name: str, restype, *argtypes):
    f = getattr(dll, name)
    f.restype, f.argtypes = restype, argtypes
    return f


_ENUM = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
_enum_windows = _api(user32, "EnumWindows", w.BOOL, _ENUM, w.LPARAM)
_is_visible = _api(user32, "IsWindowVisible", w.BOOL, w.HWND)
_text_length = _api(user32, "GetWindowTextLengthW", ctypes.c_int, w.HWND)
_window_text = _api(user32, "GetWindowTextW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
_window_pid = _api(user32, "GetWindowThreadProcessId", w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
_foreground = _api(user32, "GetForegroundWindow", w.HWND)
_set_foreground = _api(user32, "SetForegroundWindow", w.BOOL, w.HWND)
_show = _api(user32, "ShowWindow", w.BOOL, w.HWND, ctypes.c_int)
_iconic = _api(user32, "IsIconic", w.BOOL, w.HWND)
_post = _api(user32, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
_cloaked = _api(dwmapi, "DwmGetWindowAttribute", ctypes.c_long, w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD)
_open_process = _api(kernel32, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_image_name = _api(
    kernel32, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)
)
_close_handle = _api(kernel32, "CloseHandle", w.BOOL, w.HANDLE)
_shell_execute = _api(
    shell32, "ShellExecuteW", w.HINSTANCE, w.HWND, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, ctypes.c_int
)


def _program_of(handle: int) -> str:
    pid = w.DWORD()
    _window_pid(handle, ctypes.byref(pid))
    process = _open_process(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if not process:
        return ""
    try:
        buffer, size = ctypes.create_unicode_buffer(1024), w.DWORD(1024)
        return buffer.value if _image_name(process, 0, buffer, ctypes.byref(size)) else ""
    finally:
        _close_handle(process)


# ---- the Recycle Bin, the clipboard, programs in a job --------------------------------------------------


class _FileOp(ctypes.Structure):
    _fields_ = [
        ("hwnd", w.HWND), ("wFunc", w.UINT), ("pFrom", w.LPCWSTR), ("pTo", w.LPCWSTR), ("fFlags", w.WORD),
        ("fAnyOperationsAborted", w.BOOL), ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", w.LPCWSTR),
    ]  # fmt: skip


_file_operation = _api(shell32, "SHFileOperationW", ctypes.c_int, ctypes.POINTER(_FileOp))
_drive_type = _api(kernel32, "GetDriveTypeW", w.UINT, w.LPCWSTR)

_open_clipboard = _api(user32, "OpenClipboard", w.BOOL, w.HWND)
_close_clipboard = _api(user32, "CloseClipboard", w.BOOL)
_empty_clipboard = _api(user32, "EmptyClipboard", w.BOOL)
_get_clipboard = _api(user32, "GetClipboardData", w.HANDLE, w.UINT)
_set_clipboard = _api(user32, "SetClipboardData", w.HANDLE, w.UINT, w.HANDLE)
_alloc = _api(kernel32, "GlobalAlloc", w.HGLOBAL, w.UINT, ctypes.c_size_t)
_lock = _api(kernel32, "GlobalLock", ctypes.c_void_p, w.HGLOBAL)
_unlock = _api(kernel32, "GlobalUnlock", w.BOOL, w.HGLOBAL)
_free = _api(kernel32, "GlobalFree", w.HGLOBAL, w.HGLOBAL)

_create_job = _api(kernel32, "CreateJobObjectW", w.HANDLE, ctypes.c_void_p, w.LPCWSTR)
_assign_job = _api(kernel32, "AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
_end_job = _api(kernel32, "TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
_resume = _api(ntdll, "NtResumeProcess", ctypes.c_long, w.HANDLE)


def _clipboard_open(owner: int | None = None) -> None:
    for _ in range(20):  # another program may be holding it for a moment
        if _open_clipboard(owner):
            return
        time.sleep(0.05)
    raise OSError("the clipboard is busy")


# ---- real input (section 8): injected events carry no device ---------------------------------------------


class _RawDevice(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", w.USHORT),
        ("usUsage", w.USHORT),
        ("dwFlags", w.DWORD),
        ("hwndTarget", w.HWND),
    ]


class _RawHeader(ctypes.Structure):
    _fields_ = [("dwType", w.DWORD), ("dwSize", w.DWORD), ("hDevice", w.HANDLE), ("wParam", w.WPARAM)]


class _RawMouse(ctypes.Structure):
    _fields_ = [("usFlags", w.USHORT), ("ulButtons", w.ULONG), ("ulRawButtons", w.ULONG), ("lLastX", w.LONG),
                ("lLastY", w.LONG), ("ulExtraInformation", w.ULONG)]  # fmt: skip


class _RawKey(ctypes.Structure):
    _fields_ = [("MakeCode", w.USHORT), ("Flags", w.USHORT), ("Reserved", w.USHORT), ("VKey", w.USHORT),
                ("Message", w.UINT), ("ExtraInformation", w.ULONG)]  # fmt: skip


_create_window = _api(
    user32, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID,
)  # fmt: skip
_destroy_window = _api(user32, "DestroyWindow", w.BOOL, w.HWND)
_register_raw = _api(user32, "RegisterRawInputDevices", w.BOOL, ctypes.c_void_p, w.UINT, w.UINT)
_raw_data = _api(
    user32, "GetRawInputData", w.UINT, w.HANDLE, w.UINT, ctypes.c_void_p, ctypes.POINTER(w.UINT), w.UINT
)
_get_message = _api(user32, "GetMessageW", w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
_dispatch = _api(user32, "DispatchMessageW", ctypes.c_ssize_t, ctypes.POINTER(w.MSG))
_thread_message = _api(user32, "PostThreadMessageW", w.BOOL, w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
_thread_id = _api(kernel32, "GetCurrentThreadId", w.DWORD)

SETTLE = 1.0  # seconds at the start when mouse movement is not counted: keys and buttons always are
MOVE = 30  # mouse units within half a second: a resting hand makes none
WATCH_START = 2.0  # seconds Windows has to start reporting input


# Windows gives a process one raw-input registration per kind of device: the newest watcher holds it, and an
# older one that is closing must not take it away.
_raw_lock = threading.Lock()
_raw_window: list = [None]


def _watch(on_input, ready: threading.Event, ids: list[int], cancelled: threading.Event) -> None:
    window = _create_window(0, "Static", None, 0, 0, 0, 0, 0, w.HWND(-3), None, None, None)  # message-only
    devices = (_RawDevice * 2)(_RawDevice(1, 2, 0x100, window), _RawDevice(1, 6, 0x100, window))  # INPUTSINK
    with _raw_lock:  # so watch() cannot give up between the registering and the saying so
        if not cancelled.is_set() and window and _register_raw(devices, 2, ctypes.sizeof(_RawDevice)):
            _raw_window[0] = window
            ids.append(_thread_id())
    if not ids:  # watch() says so
        if window:
            _destroy_window(window)
        ready.set()
        return
    msg = w.MSG()
    ready.set()
    started, moved, since = time.monotonic(), 0, 0.0
    header = ctypes.sizeof(_RawHeader)
    buffer = ctypes.create_string_buffer(128)
    while _get_message(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message != 0x00FF:  # WM_INPUT
            _dispatch(ctypes.byref(msg))
            continue
        size = w.UINT(len(buffer))
        if _raw_data(msg.lParam, 0x10000003, buffer, ctypes.byref(size), header) in (0, 0xFFFFFFFF):
            continue
        head = _RawHeader.from_buffer(buffer)
        now = time.monotonic()
        if head.dwType == 1:
            # a key going down, not coming up, from a real keyboard
            if head.hDevice and not _RawKey.from_buffer(buffer, header).Flags & 1:
                on_input("keyboard")
        # any mouse, device or not: a precision touchpad can report none, and hands never moves the mouse
        # shortcut: when hands starts to inject input, tell its own events apart by dwExtraInfo
        elif head.dwType == 0:
            mouse = _RawMouse.from_buffer(buffer, header)
            if now - since > 0.5:
                moved, since = 0, now
            if now - started >= SETTLE:  # before that, the hand that sent the request is still leaving
                moved += abs(mouse.lLastX) + abs(mouse.lLastY)
            # buttons going down (left, right, middle, X1, X2), the wheels, or a real move
            if mouse.ulButtons & 0x0D55 or moved >= MOVE:
                on_input("mouse")
    with _raw_lock:
        if _raw_window[0] == window:
            devices = (_RawDevice * 2)(_RawDevice(1, 2, 1, None), _RawDevice(1, 6, 1, None))  # RIDEV_REMOVE
            _register_raw(devices, 2, ctypes.sizeof(_RawDevice))
            _raw_window[0] = None
    _destroy_window(window)


class Desktop:
    def __init__(self):
        self.local = threading.local()  # UI Automation objects belong to the thread that made them
        self.warmed: set[int] = set()

    def start_thread(self) -> None:
        sys.coinit_flags = 0  # multithreaded, for the thread that imports comtypes first
        import comtypes
        import comtypes.client

        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as U

        self.local.U = U
        self.local.uia = comtypes.CoCreateInstance(U.CUIAutomation._reg_clsid_, interface=U.IUIAutomation)

    # ---- windows -----------------------------------------------------------------------------------------

    def windows(self) -> list[Window]:
        found: list[Window] = []

        @_ENUM
        def each(handle, _):
            length = _text_length(handle)
            if not _is_visible(handle) or not length:
                return True
            hidden = ctypes.c_int()
            _cloaked(handle, 14, ctypes.byref(hidden), ctypes.sizeof(hidden))
            if hidden.value:
                return True
            title = ctypes.create_unicode_buffer(length + 1)
            _window_text(handle, title, length + 1)
            if title.value != "Program Manager":
                found.append(Window(handle, title.value, _program_of(handle)))
            return True

        _enum_windows(each, 0)
        return found

    def front(self) -> int | None:
        """The window the owner is looking at. Typed to Ahmad, that is the one behind Ahmad's own."""
        handle = _foreground()
        listed = self.windows()  # top-most first
        if any(win.handle == handle and win.title == OWN_TITLE for win in listed):
            return next((win.handle for win in listed if win.title != OWN_TITLE), None)
        return handle

    def focus(self, handle: int) -> None:
        if _iconic(handle):
            _show(handle, 9)  # SW_RESTORE
        if not _set_foreground(handle):
            self.local.uia.ElementFromHandle(handle).SetFocus()

    def close(self, handle: int) -> None:
        if not _post(handle, 0x0010, 0, 0):  # WM_CLOSE: the program may ask about unsaved work
            raise OSError("Windows would not pass the request on")

    # ---- controls ----------------------------------------------------------------------------------------

    def elements(self, handle: int, skip) -> list[Element]:
        U, uia = self.local.U, self.local.uia
        request = uia.CreateCacheRequest()
        for name in (
            "Name", "ControlType", "AutomationId", "IsPassword", "ValueValue", "ValueIsReadOnly",
            "IsInvokePatternAvailable", "IsTogglePatternAvailable", "IsSelectionItemPatternAvailable",
            "IsExpandCollapsePatternAvailable", "IsValuePatternAvailable", "IsTextPatternAvailable",
        ):  # fmt: skip
            request.AddProperty(getattr(U, f"UIA_{name}PropertyId"))
        request.TreeScope = U.TreeScope_Subtree
        root = uia.ElementFromHandle(handle)
        top = root.BuildUpdatedCache(request)
        if handle not in self.warmed:  # Chromium switches its tree on only once a client has asked
            self.warmed.add(handle)
            time.sleep(0.6)
            top = root.BuildUpdatedCache(request)
        found: list[Element] = []
        read = [0]  # documents read through their text pattern: a cross-process call each

        def cached(e, name):
            return e.GetCachedPropertyValue(getattr(U, f"UIA_{name}PropertyId"))

        def walk(e, where: str, depth: int) -> None:
            if len(found) >= MAX_ELEMENTS or depth > MAX_DEPTH:
                return
            role = ROLES.get(e.CachedControlType, "item")
            name = e.CachedName or ""
            password = bool(cached(e, "IsPassword"))
            can_set = bool(cached(e, "IsValuePatternAvailable")) and not cached(e, "ValueIsReadOnly")
            value = "" if password else str(cached(e, "ValueValue") or "")
            if not value and not password and role in ("document", "edit") and read[0] < MAX_DOCUMENTS:
                if cached(e, "IsTextPatternAvailable"):  # an editor or a terminal keeps its text here
                    read[0] += 1
                    value = self._text(e)
            if depth and skip(role, name, value):
                return
            can = tuple(
                pattern
                for pattern, available in (
                    ("invoke", "IsInvokePatternAvailable"),
                    ("toggle", "IsTogglePatternAvailable"),
                    ("select", "IsSelectionItemPatternAvailable"),
                    ("expand", "IsExpandCollapsePatternAvailable"),
                )
                if cached(e, available)
            )
            if can_set:
                can = (*can, "value")
            if depth:
                found.append(Element(role, name, e.CachedAutomationId or "", value, password, where, can, e))
            if role in ("window", "pane", "group", "document") and name:
                where = f"{where} {name}"[-400:]
            children = e.GetCachedChildren()
            if children:
                for i in range(children.Length):
                    walk(children.GetElement(i), where, depth + 1)

        walk(top, "", 0)
        return found

    def _text(self, e) -> str:
        U = self.local.U
        try:
            pattern = e.GetCurrentPattern(U.UIA_TextPatternId).QueryInterface(U.IUIAutomationTextPattern)
            return pattern.DocumentRange.GetText(MAX_DOCUMENT)
        except Exception:  # noqa: BLE001 (a control that will not say: carry on without its text)
            return ""

    def _pattern(self, element: Element, name: str):
        U = self.local.U
        pattern = element.ref.GetCurrentPattern(getattr(U, f"UIA_{name}PatternId"))
        return pattern.QueryInterface(getattr(U, f"IUIAutomation{name}Pattern"))

    def click(self, element: Element) -> None:
        if "invoke" in element.can:
            self._pattern(element, "Invoke").Invoke()
        elif "toggle" in element.can:
            self._pattern(element, "Toggle").Toggle()
        elif "select" in element.can:
            self._pattern(element, "SelectionItem").Select()
        else:
            self._pattern(element, "ExpandCollapse").Expand()

    def set_value(self, element: Element, text: str) -> None:
        self._pattern(element, "Value").SetValue(text)

    # ---- opening things ----------------------------------------------------------------------------------

    def resolve(self, said: str) -> tuple[str, str] | None:
        """'notepad', a path or an address -> (what to hand to Windows, what to call it), or None."""
        if _SCHEME.match(said):
            return said, said
        expanded = os.path.expandvars(os.path.expanduser(said))
        if os.path.isabs(expanded):
            found = win32.real_folder(Path(expanded).resolve())
            return (str(found), found.name) if found.exists() else None
        low = said.lower().removeprefix("the ").removeprefix("my ").removesuffix(" app").strip()
        folder = low.removesuffix(" folder").strip()
        if folder in FOLDERS:
            there = win32.real_folder((Path.home() / folder.title()).resolve())
            return str(there), f"your {folder.title()} folder"
        if low in SITES:
            return SITES[low], low
        name = NAMES.get(low, low)
        if name.endswith(":"):
            return name, low
        if found := shutil.which(name) or _app_path(name) or _start_menu(low):
            return found, low
        if _DOMAIN.match(said):
            return f"https://{said}", said
        return None

    def open(self, target: str) -> None:
        file, params = target, None
        if re.match(r"^https?:", target, re.I):  # a web address opens in Chrome, the only browser Ahmad uses
            file = _app_path("chrome")
            if not file or not _WEB.match(target):
                raise OSError("Chrome is the only browser I use, and I can't open that address in it")
            params = f'"{target}"'
        if (_shell_execute(None, "open", file, params, None, 1) or 0) <= 32:
            raise OSError("Windows would not open it")

    # ---- clipboard, files, programs ----------------------------------------------------------------------

    def clipboard_read(self) -> str:
        _clipboard_open()
        try:
            handle = _get_clipboard(13)  # CF_UNICODETEXT
            if not handle:
                return ""
            address = _lock(handle)
            try:
                return ctypes.wstring_at(address)
            finally:
                _unlock(handle)
        finally:
            _close_clipboard()

    def clipboard_write(self, text: str) -> None:
        data = ctypes.create_unicode_buffer(text)
        handle = _alloc(0x0002, ctypes.sizeof(data))  # GMEM_MOVEABLE
        address = handle and _lock(handle)
        if not address:
            if handle:
                _free(handle)
            raise OSError("no memory for the clipboard")
        ctypes.memmove(address, data, ctypes.sizeof(data))
        _unlock(handle)
        # what is written needs a window to own it: with none, Windows may refuse after the old text is gone
        window = _create_window(0, "Static", None, 0, 0, 0, 0, 0, w.HWND(-3), None, None, None)
        taken = False  # once the clipboard has it, the memory is Windows' to free
        try:
            _clipboard_open(window)
            try:
                if not (_empty_clipboard() and _set_clipboard(13, handle)):
                    raise ctypes.WinError(ctypes.get_last_error())
                taken = True
            finally:
                _close_clipboard()
        finally:
            if not taken:
                _free(handle)
            if window:
                _destroy_window(window)

    def recycle(self, path: Path) -> None:
        if str(path).startswith("\\\\") or _drive_type(path.anchor) != 3:  # not a fixed drive: no Recycle Bin
            raise OSError("that drive has no Recycle Bin")
        # ALLOWUNDO, quiet, but still ask the owner if Windows would have to delete it for good
        op = _FileOp(None, 3, f"{path}\0", None, 0x40 | 0x10 | 0x4 | 0x400 | 0x4000, False, None, None)
        if _file_operation(ctypes.byref(op)) or op.fAnyOperationsAborted or path.exists():
            raise OSError("Windows would not move it to the Recycle Bin")

    def run(
        self, argv: list[str], cwd: Path, seconds: float, stop: threading.Event
    ) -> tuple[int | None, str]:
        """(exit code, output). The code is None if it was stopped, with everything it had started."""
        job = _create_job(None, None)
        if not job:
            raise OSError("no job to keep the program in")
        try:
            process = subprocess.Popen(  # noqa: S603 (an argument list, never a shell string)
                argv,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=0x08000000 | 0x4,  # no console window; suspended until it is in the job
            )
            handle = int(process._handle)
            if not _assign_job(job, handle) or _resume(handle) < 0:  # outside the job it could not be stopped
                process.kill()
                process.wait(5)
                raise OSError("the program could not be fenced in")
            tail = bytearray()  # only the end is kept, however much it prints

            def drain() -> None:
                while chunk := process.stdout.read1(65536):
                    tail.extend(chunk)
                    del tail[: -4 * MAX_OUTPUT]  # a character is at most 4 bytes

            reader = threading.Thread(target=drain, daemon=True)
            reader.start()
            end, give_up = time.monotonic() + seconds, None
            while reader.is_alive() or process.poll() is None:
                if give_up is None and (stop.is_set() or time.monotonic() > end):
                    _end_job(job, 1)
                    give_up = time.monotonic() + 5
                elif give_up is not None and time.monotonic() > give_up:  # the job would not end
                    process.kill()
                    break
                time.sleep(0.05)
            code = None if give_up else process.returncode
            return code, bytes(tail).decode("utf-8", errors="replace")[-MAX_OUTPUT:]
        finally:
            _close_handle(job)

    # ---- real input --------------------------------------------------------------------------------------

    def watch(self, on_input):
        """Call on_input("mouse"/"keyboard") when the owner touches one, until the returned function is run.
        OSError if Windows will not say: a task the owner cannot interrupt must not start."""
        ready, ids, cancelled = threading.Event(), [], threading.Event()
        thread = threading.Thread(target=_watch, args=(on_input, ready, ids, cancelled), daemon=True)
        thread.start()
        if not ready.wait(WATCH_START):
            with _raw_lock:
                cancelled.set()  # one that is late must not take the input from the next watcher
        if not ids:
            raise OSError("Windows will not report the mouse and keyboard")

        def stop() -> None:
            _thread_message(ids[0], 0x0012, 0, 0)  # WM_QUIT

        return stop


def _app_path(name: str) -> str | None:
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}.exe"
            found = winreg.QueryValue(root, key).strip('"')
        except OSError:
            continue
        if os.path.exists(found):
            return found
    return None


def _start_menu(name: str) -> str | None:
    """The Start menu shortcut whose name is, or has as a whole word, what was said."""
    links = []
    for base in (os.environ.get("APPDATA", ""), os.environ.get("PROGRAMDATA", "")):
        folder = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        if base and folder.is_dir():
            links += folder.rglob("*.lnk")
    exact = [p for p in links if p.stem.lower() == name]
    words = [p for p in links if re.search(rf"\b{re.escape(name)}\b", p.stem.lower())]
    best = exact or sorted((p for p in words if "uninstall" not in p.stem.lower()), key=lambda p: len(p.stem))
    return str(best[0]) if best else None
