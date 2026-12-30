"""Screens at their lowest brightness at night (owner, 2026-12-31): after 10 minutes without touch, mouse or
keyboard, between 10 p.m. and 7 a.m. The next input brings each one back to what it was, also when that input
comes long after 7. What each screen had is kept in a file, so that a restart cannot leave one dark."""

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
    def __init__(self, path: Path, wanted: Callable[[], Awaitable[bool]], log: Callable[[str], None]):
        self.path, self.wanted, self.log = path, wanted, log
        self.before = self._load()  # {screen: its brightness before}, for each one that is dimmed
        self.dim = bool(self.before)  # else what is left in `before` goes back as soon as its screen listens
        self.since = time.monotonic()  # when it was dimmed, or this program began
        self.next = float("-inf")

    def _load(self) -> dict[str, int]:
        try:
            kept = json.loads(self.path.read_text("utf-8"))
            return {str(k): int(v) for k, v in kept.items()}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    def _save(self) -> None:
        if not self.before:
            self.path.unlink(missing_ok=True)
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.before), "utf-8")
        tmp.replace(self.path)

    async def look(self) -> None:
        idle, t, at = win32.idle(), time.monotonic(), datetime.now()
        if self.dim and t - idle > self.since + 1:
            self.dim, self.next = False, float("-inf")
            self.log("screens: back to their brightness")
        if self.before and not self.dim:
            await self._restore(t)
        # ten quiet minutes that are all in the night
        elif idle >= QUIET and night(at) and night(at - timedelta(seconds=QUIET)) and t >= self.next:
            self.next = t + AGAIN
            if await self.wanted():
                await self._dim(t)

    async def _dim(self, t: float) -> None:
        found = await asyncio.to_thread(read)
        new = {k: now for k, (now, low) in found.items() if k not in self.before and now > low}
        if not new:
            return
        if win32.idle() < QUIET:  # someone came while the screens were asked
            return
        self.before |= new
        self._save()  # first: a crash right after must not lose what they had
        if not self.dim:
            self.dim, self.since = True, t
            self.log(f"screens: dimmed for the night ({len(new)})")
        await asyncio.to_thread(put, {k: found[k][1] for k in new})

    async def _restore(self, t: float) -> None:
        """A screen that sleeps or is unplugged does not listen: it is tried each second at first."""
        if t < self.next:
            return
        for name in await asyncio.to_thread(put, dict(self.before)):
            del self.before[name]
        self._save()
        self.next = t + (1 if win32.idle() < 30 else AGAIN)

    async def run(self) -> None:
        while True:
            try:
                await self.look()
            except Exception as e:  # the voice must go on
                self.log(f"screens: {e.__class__.__name__}")
                await asyncio.sleep(AGAIN)
            await asyncio.sleep(0.5)
