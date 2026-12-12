"""Does your own mouse and keyboard input reach hands while an administrator window is in front?

Hands stops a task when you touch the laptop. Windows may hide input aimed at an administrator window from
normal programs, and only a person can test that. From a NORMAL PowerShell in the repo:

    & "$env:LOCALAPPDATA\\Ahmad\\venv\\Scripts\\python.exe" ops\\check-input.py

Then click into an administrator PowerShell, wait two seconds, move the mouse and type a few letters.
"""

import ctypes
import sys
import time
from collections import Counter
from ctypes import wintypes as w

from ahmad.core import win32
from ahmad.hands import desktop


def elevated(pid: int) -> bool | None:
    """Whether that program runs as administrator. None if Windows will not say."""
    process = desktop._open_process(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not process:
        return None
    token, value, size = w.HANDLE(), w.DWORD(), w.DWORD()
    try:
        if not win32._process_token(process, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
            return None
        if not win32._token_info(token, 20, ctypes.byref(value), 4, ctypes.byref(size)):  # TokenElevation
            return None
        return bool(value.value)
    finally:
        if token:
            win32._close(token)
        win32._close(process)


def front_elevated() -> bool | None:
    pid = w.DWORD()
    desktop._window_pid(desktop._foreground(), ctypes.byref(pid))
    return elevated(pid.value)


def verdict(admin: int, admin_in_front: bool) -> str:
    if admin > 3:  # more than the click that brought the window forward
        return "PASS"
    return "NOT SEEN" if admin_in_front else "NOT TESTED"


def main(seconds: float = 30) -> None:
    if ctypes.windll.shell32.IsUserAnAdmin():
        sys.exit("Run this from a normal PowerShell, not an administrator one: hands does not run elevated.")
    seen: Counter = Counter()  # (device, in front of an administrator window) -> times
    admin_in_front = False

    def on_input(device: str) -> None:
        seen[device, front_elevated()] += 1

    stop = desktop.Desktop().watch(on_input)
    print(f"Watching for {seconds:.0f} seconds. Click an administrator window, then move the mouse and type.")
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        admin_in_front = admin_in_front or front_elevated() is True
        time.sleep(0.2)
    stop()
    results = []
    for device in ("mouse", "keyboard"):
        admin, other = seen[device, True], seen[device, False]
        results.append(verdict(admin, admin_in_front))
        print(f"{device}: {results[-1]} ({admin} with an administrator window in front, {other} otherwise)")
        if unknown := seen[device, None]:
            print(f"  {unknown} more where Windows would not say what was in front; not counted.")
    if results == ["PASS", "PASS"]:
        print("PASS: hands notices you while an administrator window is in front.")
    elif not admin_in_front:
        print("NOT TESTED: no administrator window came to the front.")
    else:
        print("NOT PASSED. If you did use the device marked NOT SEEN there, tell Claude.")


if __name__ == "__main__":
    main()
