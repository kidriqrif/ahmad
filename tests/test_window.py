import asyncio
import time
import tkinter as tk

import pytest

from ahmad import window
from ahmad.assistant import Assistant
from ahmad.core import pipes, win32
from ahmad.core.store import now
from ahmad.server import Server
from ahmad.voice.client import CoreClient
from ahmad.window import Chat

ME = win32.current_sid()


@pytest.fixture(scope="module")
def tk_root():
    """One Tk for the whole module: making several in a row sometimes fails to find init.tcl."""
    try:
        r = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"no Tk on this machine: {e}")
    r.withdraw()
    yield r
    r.destroy()


@pytest.fixture
def root(tk_root):
    w = tk.Toplevel(tk_root)
    yield w
    w.destroy()


def transcript(chat):
    return chat.log.get("1.0", "end")


async def until(root, check, what):
    """Let Tk and the server's loop run until `check()` holds."""
    end = time.monotonic() + 5
    while not check():
        assert time.monotonic() < end, f"never saw: {what}"
        root.update()
        await asyncio.sleep(0.03)


async def test_a_typed_message_is_answered_and_a_reminder_summons_the_window(
    root, settings, conn, brains, monkeypatch
):
    summoned = []
    monkeypatch.setattr(Chat, "summon", lambda self: summoned.append(1))
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        chat = Chat(root, CoreClient(settings.ahmad_pipe))
        await until(root, lambda: "Connected" in transcript(chat), "connected")
        chat.entry.insert(0, "how are you")
        chat.on_enter()
        assert "you: how are you" in transcript(chat) and chat.entry.get() == ""
        await until(root, lambda: "ahmad: from nim" in transcript(chat), "the answer")
        assert not summoned  # an answer to you does not pull the window forward
        await until(root, lambda: srv.clients, "the alert subscription")
        conn.execute("INSERT INTO reminders(due, text, created) VALUES (?,?,?)", (now(), "call mum", now()))
        assert await srv.deliver_due() == 1
        await until(root, lambda: "ahmad: call mum" in transcript(chat), "the reminder")
        assert summoned == [1]
        chat.close()


async def test_a_message_with_no_core_running_says_so_and_nothing_crashes(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))  # nothing is serving this pipe
    chat.entry.insert(0, "anyone there")
    chat.on_enter()
    await until(root, lambda: "couldn't reach Ahmad's core" in transcript(chat), "the note")
    chat.close()


async def test_the_window_reconnects_when_core_comes_up_later(root, settings, conn, brains, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))
    await asyncio.sleep(0.2)
    assert "Connected" not in transcript(chat)
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        await until(root, lambda: "Connected" in transcript(chat), "connected after core started")
        chat.close()


async def test_the_first_failure_to_reach_core_is_reported_once(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))  # nothing is serving this pipe
    await until(root, lambda: "not reachable yet" in transcript(chat), "the first note")
    await asyncio.sleep(0.3)  # several more tries
    assert transcript(chat).count("not reachable yet") == 1
    chat.close()


async def test_a_line_longer_than_core_accepts_is_kept_in_the_entry(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))
    chat.entry.insert(0, "x" * (window.MAX_TEXT + 1))
    chat.on_enter()
    assert len(chat.entry.get()) == window.MAX_TEXT + 1
    assert "you:" not in transcript(chat) and "limit is 2000" in transcript(chat)
    chat.close()


def test_the_default_client_uses_the_owners_own_pipe_setting(monkeypatch):
    elsewhere = r"\\.\pipe\ahmad-test-elsewhere"
    monkeypatch.setenv("AHMAD_PIPE", elsewhere)
    assert CoreClient().pipe == elsewhere
    monkeypatch.delenv("AHMAD_PIPE")
    assert CoreClient().pipe == pipes.CORE_PIPE


async def test_a_voice_turn_shows_in_the_window_without_pulling_it_forward(
    root, settings, conn, brains, monkeypatch
):
    summoned = []
    monkeypatch.setattr(Chat, "summon", lambda self: summoned.append(1))
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        chat = Chat(root, CoreClient(settings.ahmad_pipe))
        await until(root, lambda: srv.clients, "the alert subscription")
        voice = CoreClient(settings.ahmad_pipe)  # the voice daemon is another client of the same core
        await voice.connect(alerts=True)
        assert [x async for x in voice.ask("how are you", voice=True)] == ["from nim"]
        await until(root, lambda: "you (voice): how are you" in transcript(chat), "what was heard")
        await until(root, lambda: "ahmad: from nim" in transcript(chat), "what was said")
        assert not summoned
        await voice.close()
        chat.close()
