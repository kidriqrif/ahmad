"""The parts of the real desktop that can be tried without touching anybody's screen, keys or clipboard."""

import ctypes
import importlib.util
import os
import sys
import threading
import time
from ctypes import wintypes as w
from pathlib import Path
from types import SimpleNamespace

import pytest

from ahmad.core import win32
from ahmad.hands import desktop


def registered() -> dict[int, int]:
    """usage -> window, for the raw input this process is signed up to: 2 is the mouse, 6 the keyboard."""
    size, count = ctypes.sizeof(desktop._RawDevice), w.UINT(0)
    get = ctypes.windll.user32.GetRegisteredRawInputDevices
    get(None, ctypes.byref(count), size)
    if not count.value:
        return {}
    devices = (desktop._RawDevice * count.value)()
    got = get(devices, ctypes.byref(count), size)
    return {d.usUsage: d.hwndTarget for d in devices[:got]}


def until(check) -> bool:
    end = time.monotonic() + 3
    while not check() and time.monotonic() < end:
        time.sleep(0.05)
    return check()


def test_closing_an_older_watcher_leaves_the_newer_one_listening():
    d = desktop.Desktop()
    older = d.watch(lambda device: None)
    newer = d.watch(lambda device: None)
    try:
        before = registered()
        assert set(before) == {2, 6}
        older()
        time.sleep(0.5)  # it closes on its own thread: give it the chance to do harm
        assert registered() == before
    finally:
        newer()
    assert until(lambda: registered() == {})


def test_no_watch_if_windows_will_not_report_input(monkeypatch):
    monkeypatch.setattr(desktop, "_register_raw", lambda *args: 0)
    with pytest.raises(OSError):
        desktop.Desktop().watch(lambda device: None)


def test_a_watcher_that_is_late_never_takes_the_input(monkeypatch):
    create, registered_by, gone = desktop._create_window, [], threading.Event()
    monkeypatch.setattr(desktop, "WATCH_START", 0.05)
    monkeypatch.setattr(desktop, "_create_window", lambda *args: time.sleep(0.3) or create(*args))
    monkeypatch.setattr(desktop, "_register_raw", lambda *args: registered_by.append(args) or 1)
    destroy = desktop._destroy_window
    monkeypatch.setattr(desktop, "_destroy_window", lambda window: (destroy(window), gone.set()))
    with pytest.raises(OSError):
        desktop.Desktop().watch(lambda device: None)
    assert gone.wait(3) and registered_by == []


def noticed(monkeypatch, *events) -> list[str]:
    """What the watcher reports when Windows hands it (seconds after it starts, "key" | "mouse", fields).
    No real input is read."""
    queue, seen, clock = list(events), [], [100.0]

    def get_message(msg, *args):
        if not queue:
            return 0
        msg._obj.message = 0x00FF  # WM_INPUT
        return 1

    def raw_data(handle, command, buffer, size, header):
        at, kind, fields = queue.pop(0)
        clock[0] = 100.0 + at
        head = desktop._RawHeader(dwType=1 if kind == "key" else 0, hDevice=fields.pop("device", 1))
        body = desktop._RawKey(**fields) if kind == "key" else desktop._RawMouse(**fields)
        ctypes.memmove(buffer, bytes(head) + bytes(body), ctypes.sizeof(head) + ctypes.sizeof(body))
        return ctypes.sizeof(head) + ctypes.sizeof(body)

    monkeypatch.setattr(desktop, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(desktop, "_register_raw", lambda *args: 1)
    monkeypatch.setattr(desktop, "_get_message", get_message)
    monkeypatch.setattr(desktop, "_raw_data", raw_data)
    desktop._watch(seen.append, threading.Event(), [], threading.Event())
    return seen


@pytest.mark.parametrize(
    "event, device",
    [
        ((0.1, "key", {}), "keyboard"),  # keys and buttons count from the first moment
        ((0.1, "mouse", {"ulButtons": 0x0001}), "mouse"),
        ((0.1, "mouse", {"lLastX": 200}), None),  # the hand that asked is still leaving
        ((1.5, "mouse", {"lLastX": 200}), "mouse"),
        ((1.5, "mouse", {"lLastX": 3}), None),  # jitter
        ((1.5, "key", {"Flags": 1}), None),  # a key coming up
        ((1.5, "key", {"device": 0}), None),  # injected, not the owner
    ],
)
def test_what_counts_as_the_owner_touching_the_laptop(monkeypatch, event, device):
    at, kind, fields = event
    assert noticed(monkeypatch, (at, kind, dict(fields))) == ([device] if device else [])


def test_movement_from_the_first_second_is_not_carried_over(monkeypatch):
    moved = [(0.9, "mouse", {"lLastX": 200}), (1.1, "mouse", {"lLastX": 1})]
    assert noticed(monkeypatch, *moved) == []


def run(code: str, seconds: float = 20) -> tuple[int | None, str]:
    return desktop.Desktop().run([sys.executable, "-c", code], Path.home(), seconds, threading.Event())


def test_only_the_end_of_a_long_output_is_kept():
    code, out = run("import sys; sys.stdout.write('a' * 3_000_000 + 'END')")
    assert code == 0 and out.endswith("END") and len(out) == desktop.MAX_OUTPUT


def test_a_program_that_runs_too_long_is_stopped_with_what_it_started():
    started = time.monotonic()
    code, out = run(
        "import subprocess, sys; print('hi', flush=True);"
        "subprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])",
        seconds=3,
    )
    assert code is None and "hi" in out and time.monotonic() - started < 15


def test_a_program_that_cannot_be_fenced_in_never_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop, "_assign_job", lambda job, process: 0)
    mark = tmp_path / "ran"
    with pytest.raises(OSError):
        run(f"import pathlib; pathlib.Path({str(mark)!r}).write_text('x')")
    time.sleep(1)
    assert not mark.exists()


def test_a_close_that_windows_will_not_pass_on_is_reported(monkeypatch):
    monkeypatch.setattr(desktop, "_post", lambda *args: 0)
    with pytest.raises(OSError):
        desktop.Desktop().close(1)


@pytest.mark.parametrize("works", [True, False])
def test_clipboard_text_is_written_with_a_window_to_own_it(monkeypatch, works):
    opened, freed, free = [], [], desktop._free
    # the owner's clipboard is never touched
    monkeypatch.setattr(desktop, "_open_clipboard", lambda owner: opened.append(owner) or 1)
    monkeypatch.setattr(desktop, "_close_clipboard", lambda: 1)
    monkeypatch.setattr(desktop, "_empty_clipboard", lambda: 1)
    monkeypatch.setattr(desktop, "_set_clipboard", lambda kind, handle: works)
    monkeypatch.setattr(desktop, "_free", lambda handle: freed.append(handle) or free(handle))
    if works:
        desktop.Desktop().clipboard_write("hi")
    else:
        with pytest.raises(OSError):
            desktop.Desktop().clipboard_write("hi")
    assert opened[0] and len(freed) == (0 if works else 1)


def test_the_input_check_tells_an_administrator_program_from_the_rest():
    path = Path(__file__).parents[1] / "ops" / "check-input.py"
    spec = importlib.util.spec_from_file_location("check_input", path)
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    assert check.elevated(os.getpid()) is bool(ctypes.windll.shell32.IsUserAnAdmin())
    assert check.elevated(0) is None  # the idle process: Windows will not say
    assert [check.verdict(9, True), check.verdict(1, True), check.verdict(0, False)] == [
        "PASS",
        "NOT SEEN",
        "NOT TESTED",
    ]


def test_opening_my_desktop_opens_the_one_windows_shows(tmp_path, monkeypatch):
    home, shown = tmp_path / "home", tmp_path / "home" / "OneDrive" / "Desktop"
    shown.mkdir(parents=True)
    (shown / "a.txt").write_text("x")
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(win32, "known_folder", lambda name: shown if name == "Desktop" else None)
    resolve = desktop.Desktop.resolve
    assert resolve(None, "my desktop folder") == (str(shown.resolve()), "your Desktop folder")
    assert resolve(None, "~/Desktop/a.txt") == (str(shown.resolve() / "a.txt"), "a.txt")


@pytest.mark.parametrize(
    ("said", "url"),
    [
        ("gmail", "https://mail.google.com"),
        ("my email", "https://mail.google.com"),
        ("the support inbox", "https://mail.google.com"),
        ("YouTube", "https://www.youtube.com"),
    ],
)
def test_a_site_said_by_name_is_a_web_address(said, url):
    assert desktop.Desktop.resolve(None, said) == (url, said.lower().removeprefix("the ").removeprefix("my "))


def test_a_web_address_opens_in_chrome_and_nothing_else(monkeypatch):
    calls = []
    monkeypatch.setattr(desktop, "_shell_execute", lambda *a: calls.append(a) or 42)
    monkeypatch.setattr(
        desktop, "_app_path", lambda name: r"C:\Chrome\chrome.exe" if name == "chrome" else None
    )
    open_ = desktop.Desktop.open
    open_(None, "https://gmail.com/mail")
    assert calls == [(None, "open", r"C:\Chrome\chrome.exe", '"https://gmail.com/mail"', None, 1)]
    for flag in ("https://x.com --remote-debugging-port=9222", 'https://x.com"--user-data-dir=c:\\x'):
        with pytest.raises(OSError):
            open_(None, flag)
    assert len(calls) == 1  # neither was handed to Windows
    open_(None, r"C:\Users\a\notes.txt")  # files and programs go as they were
    assert calls[-1] == (None, "open", r"C:\Users\a\notes.txt", None, None, 1)


def test_a_web_address_is_refused_when_chrome_is_not_installed(monkeypatch):
    monkeypatch.setattr(desktop, "_shell_execute", lambda *a: pytest.fail("must not open it"))
    monkeypatch.setattr(desktop, "_app_path", lambda name: None)
    with pytest.raises(OSError, match="Chrome"):
        desktop.Desktop.open(None, "https://gmail.com")


def test_windows_says_where_the_documents_are():  # the real call, not the stand-in
    assert win32.known_folder("Documents").is_absolute()


def test_typed_to_ahmad_the_front_window_is_the_one_behind_his_own(monkeypatch):
    from ahmad.window import TITLE

    d = desktop.Desktop()
    notes = desktop.Window(1, "Notes", "notepad.exe")
    monkeypatch.setattr(d, "windows", lambda: [desktop.Window(2, TITLE, "pythonw.exe"), notes])
    monkeypatch.setattr(desktop, "_foreground", lambda: 2)
    assert d.front() == 1
    monkeypatch.setattr(desktop, "_foreground", lambda: 1)
    assert d.front() == 1


def test_recycling_asks_for_the_recycle_bin(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(desktop, "_file_operation", lambda op: asked.append(op._obj.fFlags) or 0)
    monkeypatch.setattr(desktop, "_drive_type", lambda anchor: 3)
    desktop.Desktop().recycle(tmp_path / "not there")  # the shell is never reached
    assert asked[0] & 0x40  # FOF_ALLOWUNDO: without it the delete is for good
