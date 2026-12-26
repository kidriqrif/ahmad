"""The parts of the real desktop that can be tried without touching anybody's screen, keys or clipboard."""

import sys
import threading
import time
from pathlib import Path

import pytest

from ahmad.core import win32
from ahmad.hands import desktop


def run_all(code: str, seconds: float = 20) -> tuple[int | None, str, bool]:
    return desktop.Desktop().run([sys.executable, "-c", code], Path.home(), seconds, threading.Event())


def run(code: str, seconds: float = 20) -> tuple[int | None, str]:
    code, out, left = run_all(code, seconds)
    assert not left
    return code, out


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


def test_a_drive_without_a_recycle_bin_is_refused_before_the_shell_is_asked(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(desktop, "_file_operation", lambda op: asked.append(op) or 0)
    monkeypatch.setattr(desktop, "_drive_type", lambda anchor: 2)  # a USB stick
    with pytest.raises(OSError, match="Recycle Bin"):
        desktop.Desktop().recycle(tmp_path / "a.txt")
    assert not asked


def test_an_app_the_program_opened_is_not_ended_with_it(tmp_path):
    mark = tmp_path / "lived"
    app = f"import pathlib, time; time.sleep(5); pathlib.Path({str(mark)!r}).write_text('x')"
    code, out, left = run_all(
        f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {app!r}]); print('opened')"
    )
    assert code == 0 and "opened" in out and left  # and it is said to run on
    end = time.monotonic() + 20
    while not mark.exists() and time.monotonic() < end:
        time.sleep(0.2)
    assert mark.exists()


@pytest.mark.parametrize("by", ["stop", "deadline"])
def test_what_a_finished_program_left_is_ended_while_it_is_still_waited_for(tmp_path, monkeypatch, by):
    lived, stop = tmp_path / "lived", threading.Event()
    app = f"import pathlib, time; time.sleep(4); pathlib.Path({str(lived)!r}).write_text('x')"
    code = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {app!r}])"
    real, late = desktop.subprocess.Popen, []

    class Popen(real):
        def poll(self):
            if (code := super().poll()) is not None and not late:  # it has ended; the app holds the output
                late.append(1)
                if by == "stop":
                    stop.set()
                else:
                    now = time.monotonic
                    monkeypatch.setattr(desktop.time, "monotonic", lambda: now() + 60)
            return code

    monkeypatch.setattr(desktop.subprocess, "Popen", Popen)
    ended, _, left = desktop.Desktop().run([sys.executable, "-c", code], Path.home(), 30, stop)
    assert late and ended is None and not left
    time.sleep(5)
    assert not lived.exists()


@pytest.mark.parametrize("by", ["stop", "deadline"])
def test_a_stop_in_the_last_wait_ends_what_was_left(tmp_path, monkeypatch, by):
    lived, stop = tmp_path / "lived", threading.Event()
    app = f"import pathlib, time; time.sleep(4); pathlib.Path({str(lived)!r}).write_text('x')"
    code = (
        "import subprocess, sys; from subprocess import DEVNULL;"  # it does not hold the output
        f"subprocess.Popen([sys.executable, '-c', {app!r}], stdout=DEVNULL, stderr=DEVNULL)"
    )
    sleep, now = time.sleep, time.monotonic

    def the_last_wait(_):
        sleep(3)  # it has ended by now, and its output with it
        if by == "stop":
            stop.set()
        else:
            monkeypatch.setattr(desktop.time, "monotonic", lambda: now() + 60)

    monkeypatch.setattr(desktop.time, "sleep", the_last_wait)
    ended, _, left = desktop.Desktop().run([sys.executable, "-c", code], Path.home(), 30, stop)
    assert ended == (None if by == "stop" else 0) and not left  # it ended by itself, before the deadline
    sleep(5)
    assert not lived.exists()
