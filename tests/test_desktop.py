"""The parts of the real desktop that can be tried without touching anybody's screen, keys or clipboard."""

import ctypes
import importlib.util
import os
import sys
import threading
import time
from ctypes import wintypes as w
from pathlib import Path

import pytest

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
