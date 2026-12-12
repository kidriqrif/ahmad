"""Does your own mouse and keyboard input reach hands while an administrator window is in front?

Hands stops a task when you touch the laptop. Windows may hide input aimed at an administrator window from
normal programs, and only a person can test that. From a NORMAL PowerShell in the repo:

    & "$env:LOCALAPPDATA\\Ahmad\\venv\\Scripts\\python.exe" ops\\check-input.py

Then click into an administrator PowerShell, wait two seconds, and move the touchpad or mouse.
"""

import ctypes
import sys
import time

from ahmad.hands.desktop import Desktop


def front_title() -> str:
    user = ctypes.windll.user32
    text = ctypes.create_unicode_buffer(200)
    user.GetWindowTextW(user.GetForegroundWindow(), text, 200)
    return text.value


def main(seconds: float = 30) -> None:
    if ctypes.windll.shell32.IsUserAnAdmin():
        sys.exit("Run this from a normal PowerShell, not an administrator one: hands does not run elevated.")
    seen = {"admin": 0, "other": 0}
    in_front = False

    def on_input() -> None:
        seen["admin" if front_title().startswith("Administrator") else "other"] += 1

    stop = Desktop().watch(on_input)
    print(f"Watching for {seconds:.0f} seconds. Click an administrator window, then move and type in it.")
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        in_front = in_front or front_title().startswith("Administrator")
        time.sleep(0.2)
    stop()
    print(f"Input seen: {seen['admin']} with an administrator window in front, {seen['other']} otherwise.")
    if seen["admin"] > 3:  # more than the click that brought the window forward
        print("PASS: hands notices you while an administrator window is in front.")
    elif in_front:
        print("FAIL: hands does not notice you there. Tell Claude.")
    else:
        print("NOT TESTED: no window whose title starts with 'Administrator' came to the front.")


if __name__ == "__main__":
    main()
