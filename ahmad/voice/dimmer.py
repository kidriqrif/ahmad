"""Screens at their lowest brightness at night (owner, 2026-12-31): after 10 minutes without touch, mouse or
keyboard, between 10 p.m. and 7 a.m. A video that plays counts as someone there. The next input brings each
one back to what it was, also when that input comes long after 7. What each screen had is kept in a file, so
that a restart cannot leave one dark."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import time
from collections.abc import Awaitable, Callable
from ctypes import wintypes as wt
from datetime import datetime, timedelta
from pathlib import Path

from ahmad.core import win32

FROM, UNTIL = 22, 7  # the hours of the night
QUIET = 600  # seconds without input
ASK = 5  # seconds between two questions whether it is still turned on
AGAIN = 60  # seconds before a screen that did not listen is tried again
LCD = {"laptop plugged in": 1, "laptop on battery": 2}  # Windows keeps one brightness for each

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_user = ctypes.WinDLL("user32")
_dxva = ctypes.WinDLL("dxva2")
_OPEN = win32.api(
    _kernel, "CreateFileW", ctypes.c_void_p, wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD,
    wt.DWORD, ctypes.c_void_p,
)  # fmt: skip
_LEVELS, _QUERY, _SET = 0x230494, 0x230498, 0x23049C  # IOCTL_VIDEO_..._BRIGHTNESS


class _Physical(ctypes.Structure):
    _fields_ = [("handle", ctypes.c_void_p), ("name", wt.WCHAR * 128)]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("all", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD),
        ("device", wt.WCHAR * 32),
    ]  # fmt: skip


class _Display(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("name", wt.WCHAR * 32), ("text", wt.WCHAR * 128), ("flags", wt.DWORD),
        ("id", wt.WCHAR * 128), ("key", wt.WCHAR * 128),
    ]  # fmt: skip


_EACH = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)


@contextlib.contextmanager
def _lcd():
    """Ask the laptop's own panel; None when there is none, or its lid is closed."""
    handle = _OPEN(r"\\.\LCD", 0xC0000000, 3, None, 3, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        yield None
        return

    def ask(code: int, given: bytes = b"") -> bytes | None:
        out, n = (ctypes.c_ubyte * 256)(), wt.DWORD()
        ok = _kernel.DeviceIoControl(
            ctypes.c_void_p(handle), code, given or None, len(given), out, 256, ctypes.byref(n), None
        )
        return bytes(out[: n.value]) if ok else None

    try:
        yield ask
    finally:
        _kernel.CloseHandle(ctypes.c_void_p(handle))


@contextlib.contextmanager
def _monitors():
    """The outside monitors as {name that stays the same: handle}."""
    screens: list[int] = []
    _user.EnumDisplayMonitors(None, None, _EACH(lambda m, *_: screens.append(m) or True), 0)
    found: dict[str, int] = {}
    for m in screens:
        info, device = _MonitorInfo(ctypes.sizeof(_MonitorInfo)), _Display(ctypes.sizeof(_Display))
        n = wt.DWORD()
        if not _user.GetMonitorInfoW(wt.HMONITOR(m), ctypes.byref(info)):
            continue
        if not _dxva.GetNumberOfPhysicalMonitorsFromHMONITOR(wt.HMONITOR(m), ctypes.byref(n)) or not n.value:
            continue
        some = (_Physical * n.value)()
        if not _dxva.GetPhysicalMonitorsFromHMONITOR(wt.HMONITOR(m), n, some):
            continue
        for i, one in enumerate(some):
            _user.EnumDisplayDevicesW(info.device, i, ctypes.byref(device), 1)
            found[f"{device.id or info.device} {i}"] = one.handle
    try:
        yield found
    finally:
        for handle in found.values():
            _dxva.DestroyPhysicalMonitor(ctypes.c_void_p(handle))


def _level(handle: int) -> tuple[int, int] | None:
    low, at, high = wt.DWORD(), wt.DWORD(), wt.DWORD()
    ok = _dxva.GetMonitorBrightness(
        ctypes.c_void_p(handle), ctypes.byref(low), ctypes.byref(at), ctypes.byref(high)
    )
    return (at.value, low.value) if ok and high.value > low.value else None


def read() -> dict[str, tuple[int, int]]:
    """{screen: (its brightness now, its lowest)} for each one that can be told."""
    found = {}
    with _lcd() as ask:
        if ask and (levels := ask(_LEVELS)) and (now := ask(_QUERY)) and len(now) >= 3:
            found |= {name: (now[power], min(levels)) for name, power in LCD.items()}
    with _monitors() as monitors:
        for name, handle in monitors.items():
            if level := _level(handle):
                found[name] = level
    return found


def put(wanted: dict[str, int]) -> set[str]:
    """Set each of these screens, and name the ones that have it now."""
    done = set()
    if LCD.keys() & wanted.keys():
        with _lcd() as ask:
            for name, power in LCD.items() if ask else ():
                if name in wanted:
                    level = wanted[name]
                    if ask(_SET, bytes((power, level, level))) is not None:
                        done.add(name)
    if wanted.keys() - LCD.keys():
        with _monitors() as monitors:
            for name, handle in monitors.items():
                if name in wanted and _dxva.SetMonitorBrightness(ctypes.c_void_p(handle), wanted[name]):
                    done.add(name)
    return done


def night(t: datetime) -> bool:
    return t.hour >= FROM or t.hour < UNTIL


class Dimmer:
    """`wanted` says whether the owner left it on, None when nobody knows."""

    def __init__(self, path: Path, wanted: Callable[[], Awaitable[bool | None]], log: Callable[[str], None]):
        self.path, self.wanted, self.log = path, wanted, log
        # {screen: its brightness before}: dimmed now, or it did not listen when it was to go back
        self.before: dict[str, int] = {}
        self.input: int | None = None  # the last input before the screens were dimmed; None: they are not
        self._load()
        self.ask_at = self.dim_at = self.back_at = self.video_at = float("-inf")

    def _load(self) -> None:
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError, KeyError):
            kept = json.loads(self.path.read_text("utf-8"))
            self.before = {str(k): int(v) for k, v in kept["before"].items()}
            self.input = kept["input"]

    def _save(self) -> None:
        if not self.before:
            self.path.unlink(missing_ok=True)
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"input": self.input, "before": self.before}), "utf-8")
        tmp.replace(self.path)

    async def look(self) -> None:
        t, at = time.monotonic(), datetime.now()
        if self.input is not None and win32.last_input() != self.input:
            self._back()
        last = win32.last_input()  # before all that is waited for: whoever comes meanwhile stops the dimming
        if win32.display_held():
            self.video_at = t
        # ten quiet minutes that are all in the night, and all after the last video
        alone = min(win32.idle(), t - self.video_at) >= QUIET
        quiet = alone and night(at) and night(at - timedelta(seconds=QUIET))
        if (quiet or self.input is not None) and t >= self.ask_at:
            self.ask_at = t + ASK
            on = await self.wanted()
            if on is False and self.input is not None:  # turned off by voice or by text
                self._back()
            elif on and quiet and t >= self.dim_at:
                self.dim_at = t + AGAIN
                await self._dim(last)
        if self.before and self.input is None and t >= self.back_at:
            await self._restore(t)

    def _back(self) -> None:
        self.input, self.back_at, self.dim_at = None, float("-inf"), float("-inf")
        self.log("screens: back to their brightness")

    async def _dim(self, last: int | None) -> None:
        """Dim each screen that is not dark, also one that came or did not listen the last time."""
        found = await asyncio.to_thread(read)
        bright = {k: (now, low) for k, (now, low) in found.items() if now > low}
        # or someone came, or a video began, since `last`
        if not bright or win32.last_input() != last or win32.display_held():
            return
        self.before = {k: now for k, (now, _) in bright.items()} | self.before
        if self.input is None:
            self.input = last
            self.log(f"screens: dimmed for the night ({len(bright)})")
            if not LCD.keys() & found.keys():
                self.log("screens: the laptop's own gave no answer")
        self._save()  # first: a crash right after must not lose what they had
        await asyncio.to_thread(put, {k: low for k, (_, low) in bright.items()})

    async def _restore(self, t: float) -> None:
        """A screen that sleeps or is unplugged does not listen: it is tried each second at first."""
        for name in await asyncio.to_thread(put, dict(self.before)):
            del self.before[name]
        self._save()
        self.back_at = t + (1 if win32.idle() < 30 else AGAIN)

    async def run(self) -> None:
        while True:
            try:
                await self.look()
            except Exception as e:  # the voice must go on
                self.log(f"screens: {e.__class__.__name__}")
                await asyncio.sleep(AGAIN)
            await asyncio.sleep(0.5)
