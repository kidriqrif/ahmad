"""What this laptop is and how it is doing, read straight from Windows: no model, no network, stdlib only.
Everything here is machine-wide, so the core's own account can read it."""

from __future__ import annotations

import ctypes
import functools
import os
import re
import shutil
import winreg
from ctypes import wintypes as wt

_BIOS = r"HARDWARE\DESCRIPTION\System\BIOS"
_PROCESSOR = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
_DISPLAY = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0000"
_VERSION = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)


class _Power(ctypes.Structure):  # SYSTEM_POWER_STATUS
    _fields_ = [
        ("ac", ctypes.c_ubyte),
        ("flag", ctypes.c_ubyte),
        ("percent", ctypes.c_ubyte),
        ("saver", ctypes.c_ubyte),
        ("seconds", wt.DWORD),
        ("full_seconds", wt.DWORD),
    ]


class _Memory(ctypes.Structure):  # MEMORYSTATUSEX
    _fields_ = [("length", wt.DWORD), ("load", wt.DWORD)] + [
        (name, ctypes.c_ulonglong)
        for name in ("total", "free", "page", "free_page", "virtual", "free_virtual", "extended")
    ]


def _registry(key: str, name: str) -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
            return " ".join(str(winreg.QueryValueEx(k, name)[0]).split())
    except OSError:
        return ""


def _gigabytes(n: int) -> int:
    return round(n / 2**30)  # as Windows itself counts them


def _power() -> _Power | None:
    status = _Power()
    return status if _kernel.GetSystemPowerStatus(ctypes.byref(status)) else None


def _memory() -> _Memory | None:
    status = _Memory(length=ctypes.sizeof(_Memory))
    return status if _kernel.GlobalMemoryStatusEx(ctypes.byref(status)) else None


def _drive():
    return shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")


def _count(n: int, unit: str) -> str:
    return f"{n} {unit}{'' if n == 1 else 's'}"


def _span(seconds: int) -> str:
    """Its two biggest parts: "2 days and 3 hours", "1 hour and 5 minutes"."""
    days, rest = divmod(seconds // 60, 24 * 60)
    hours, minutes = divmod(rest, 60)
    parts = [_count(n, u) for n, u in ((days, "day"), (hours, "hour"), (minutes, "minute")) if n]
    return " and ".join(parts[:2]) or "less than a minute"


def battery() -> str:
    p = _power()
    if p is not None and p.flag != 255 and p.flag & 128:
        return "This computer has no battery."
    if p is None or p.percent > 100:
        return "I can't read the battery right now."
    said = f"Battery's at {p.percent} percent"
    if p.ac == 1:
        return f"{said}, and you're plugged in."
    if p.seconds == 0xFFFFFFFF:  # Windows hasn't worked it out yet
        return f"{said}, and you're not plugged in."
    return f"{said}, with about {_span(p.seconds)} left."


def charge() -> tuple[int, bool] | None:
    """(percent, plugged in), or None if there is no battery or Windows can't say."""
    p = _power()
    if p is None or p.flag == 255 or p.flag & 128 or p.percent > 100:
        return None
    return p.percent, p.ac == 1


def free_space() -> int:
    """Bytes free on the main drive."""
    return _drive().free


def memory() -> str:
    m = _memory()
    if m is None:
        return "I can't read the memory right now."
    return f"{m.load} percent of your {_gigabytes(m.total)} gigabytes of memory is in use."


def disk() -> str:
    d = _drive()
    return f"{_gigabytes(d.free)} gigabytes are free out of {_gigabytes(d.total)} on your main drive."


def uptime() -> str:
    tick = _kernel.GetTickCount64
    tick.restype = ctypes.c_ulonglong
    return f"Windows has been running for {_span(tick() // 1000)}."


def _plain(name: str) -> str:
    """A maker's product string as it is said: no (R), (TM) or clock speed."""
    return " ".join(re.sub(r"\((?:R|TM)\)|\bCPU\b|@.*$", " ", name).split())


@functools.cache  # none of it changes while Ahmad runs
def specs() -> str:
    maker = _registry(_BIOS, "SystemManufacturer")
    maker = maker.title() if maker.isupper() and len(maker) > 3 else maker  # "LENOVO", but "HP"
    model = _registry(_BIOS, "SystemFamily") or _registry(_BIOS, "SystemProductName")
    build = _registry(_VERSION, "CurrentBuild")
    windows = "Windows 11" if build.isdigit() and int(build) >= 22000 else "Windows 10"
    name = " ".join(x for x in (maker, model) if x) or "computer"
    m = _memory()
    ram = f"{_gigabytes(m.total)} gigabytes of memory and " if m else ""
    said = f"It's a {name} running {windows}, with {ram}a {_gigabytes(_drive().total)} gigabyte main drive."
    if processor := _plain(_registry(_PROCESSOR, "ProcessorNameString")):
        said += f" The processor is {processor}."
    if graphics := _plain(_registry(_DISPLAY, "DriverDesc")):
        said += f" The graphics are {graphics}."
    return said


def status() -> str:
    return f"{battery()} {memory()} {disk()} {uptime()}"


def about() -> str:
    """For the chat and planner prompts, so they know what they're running on."""
    return f"About the owner's laptop: {specs()}"


def read(what: str) -> str:
    topics = {"battery": battery, "memory": memory, "disk": disk, "uptime": uptime, "specs": specs}
    return topics.get(what, status)()
