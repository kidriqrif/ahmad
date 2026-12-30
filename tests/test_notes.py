"""Notes and to-dos: Markdown files in the work folder's notes/ directory."""

import ctypes
import subprocess
from contextlib import contextmanager
from ctypes import wintypes as wt

import pytest

from ahmad import skills
from ahmad.assistant import Assistant
from ahmad.core import win32
from ahmad.intents import normalise

USERS = "S-1-5-32-545"


def icacls(*args):
    subprocess.run(["icacls", *map(str, args)], check=True, capture_output=True)  # noqa: S603, S607


@contextmanager
def locked(path):
    """Another program holding the file without sharing it, as some editors and scanners do."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wt.HANDLE
    kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    assert handle != wt.HANDLE(-1).value, ctypes.get_last_error()
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


@contextmanager
def unwritable(folder):
    me = f"*{win32.current_sid()}"
    icacls(folder, "/deny", f"{me}:(WD,AD)")
    try:
        yield
    finally:
        icacls(folder, "/remove:d", me)


@pytest.fixture
def ahmad(settings, conn, brains):
    return Assistant(settings, conn, brains)


async def say(a, text, verified=True):
    return " ".join([line async for line in a.hear(text, verified)])


def lines(settings, name):
    return (settings.ahmad_work / "notes" / name).read_text().splitlines()


@pytest.mark.parametrize(
    ("said", "kind", "target"),
    [
        ("note that the gate code is 4471", "self.note", "note"),
        ("make a note that I parked on level 3", "self.note", "note"),
        ("take a note: call the bank", "self.note", "note"),
        ("note down the plumber's number", "self.note", "note"),
        ("add buy milk to my to-do list", "self.note", "todo"),
        ("put call Sam on my todo list", "self.note", "todo"),
        ("add eggs to my to do", "self.note", "todo"),
        ("what's on my to-do list?", "read.notes", "todo"),
        ("read me my todo list", "read.notes", "todo"),
        ("what's on my to-do list this week?", "read.notes", "todo"),
        ("what do I have to do this week?", "read.notes", "todo"),
        ("tick off milk", "organise.notes", "tick"),
        ("cross the eggs off", "organise.notes", "tick"),
        ("mark call Sam as done", "organise.notes", "tick"),
        ("tick off milk from my to-do list", "organise.notes", "tick"),
    ],
)
def test_every_notes_phrasing(said, kind, target):
    a = skills.match(normalise(said), raw=said)
    assert a is not None and (a.kind, a.target) == (kind, target)


@pytest.mark.parametrize(
    ("said", "items"),
    [
        (
            "ok to do this week is completing vanta eclipse onboarding to play store "
            "and making vids to promote laree",
            [
                "completing vanta eclipse onboarding to play store this week",
                "making vids to promote laree this week",
            ],
        ),
        (
            "My to-dos for tomorrow are buy milk, call Sam, and pay rent.",
            ["buy milk", "call Sam", "pay rent"],
        ),
        ("To do today: fix Sam's bike", ["fix Sam's bike today"]),
        ("things to do this week are research and development", ["research and development this week"]),
        (
            "to do this week is baking bread and everything else",
            ["baking bread and everything else this week"],
        ),
        (
            "things to do today are washing the car and calling Sam",
            ["washing the car today", "calling Sam today"],
        ),
        ("to do this week is getting a visa", ["getting a visa this week"]),
        ("to do today is long run", ["long run today"]),
        ("things to do today are buy milk, call Sam", ["buy milk today", "call Sam today"]),
        ("To do today is swimming and running", ["swimming today", "running today"]),
        ("to do today is baking bread and pudding", ["baking bread and pudding today"]),
        ("To do this month: call Sam this month, buy eggs", ["call Sam this month", "buy eggs this month"]),
        ("To do today:\n- buy milk\n- call Sam", ["buy milk today", "call Sam today"]),
    ],
)
def test_things_to_do_told_as_a_plan(said, items):
    a = skills.match(normalise(said), raw=said)
    if "tomorrow" in said:
        items = [f"{x} tomorrow" for x in items]
    assert (a.kind, a.target, a.details["text"].split("\n")) == ("self.note", "todo", items)


@pytest.mark.parametrize(
    "said",
    [
        "things to do this week in Singapore",
        "my to do list this week is too long",
        "to do this week is nothing",
        "things to do this weekend are hard to find",
        "my to-dos this week are piling up",
        "is what I have to do this week a lot",
        "to do this week is what?",
        "to do this week is laree videos?",
    ],
)
def test_not_a_plan(said):
    a = skills.match(normalise(said), raw=said)
    assert a is None or a.kind != "self.note"


def test_a_day_inside_another_word_is_not_the_day():
    said = "To do tomorrow: buy Tomorrowland tickets"
    a = skills.match(normalise(said), raw=said)
    assert a.details["text"] == "buy Tomorrowland tickets tomorrow"


async def test_a_plan_that_names_laree_goes_on_the_list_and_comes_off_together(ahmad, settings):
    await say(ahmad, "add buy milk to my to-do list")
    said = "ok to do this week is finishing the store page and making vids to promote laree"
    assert await say(ahmad, said) == "Okay, 2 things added to your to-do list."
    assert lines(settings, "todo.md") == [
        "- [ ] buy milk",
        "- [ ] finishing the store page this week",
        "- [ ] making vids to promote laree this week",
    ]
    assert await say(ahmad, "undo that") == "Okay, taken back."
    assert lines(settings, "todo.md") == ["- [ ] buy milk"]


@pytest.mark.parametrize("said", ["mark my words", "notebook prices in Singapore", "note"])
def test_not_notes(said):
    a = skills.match(normalise(said), raw=said)
    assert a is None or a.kind not in ("self.note", "organise.notes")


def test_notes_keep_what_was_said():
    a = skills.match(
        normalise("Ahmad, note that Sam's flat is 12-04B."), raw="Ahmad, note that Sam's flat is 12-04B."
    )
    assert a.details["text"] == "Sam's flat is 12-04B"


@pytest.mark.parametrize(
    ("said", "text"),
    [
        ("Note that use C++.", "use C++"),
        ("Add #42 to my to-do list.", "#42"),
        ("note that it's done!", "it's done"),
        ("Note that #a.", "#a"),
        ("Add C! to my to-do list.", "C!"),
        ("Note that #note.", "#note"),
        ("Add add to my to-do list.", "add"),
        ("Add list to my to-do list.", "list"),
    ],
)
def test_notes_keep_punctuation_at_the_edges(said, text):
    assert skills.match(normalise(said), raw=said).details["text"] == text


async def test_a_note_lands_in_notes_md(ahmad, settings):
    icacls(settings.ahmad_work, "/grant", f"*{USERS}:(OI)(CI)M")  # as setup grants the owner the folder
    assert await say(ahmad, "Note that the WiFi code is 4471-B.") == "Okay, noted."
    [line] = lines(settings, "notes.md")
    assert line.startswith("- 20") and line.endswith(": the WiFi code is 4471-B")
    # it takes the folder's permissions, so the owner can open and edit it too
    assert USERS in win32.file_sids(settings.ahmad_work / "notes" / "notes.md")


async def test_a_list_saved_by_a_windows_editor(ahmad, settings):
    notes = settings.ahmad_work / "notes"
    notes.mkdir()
    (notes / "todo.md").write_bytes(b"\xef\xbb\xbf- [ ] caf\xc3\xa9 run\r\n")  # byte order mark and CRLF
    assert await say(ahmad, "what's on my to-do list") == "Just one thing: caf\u00e9 run."
    (notes / "todo.md").write_bytes("- [ ] milk\r\n".encode("utf-16"))
    assert await say(ahmad, "what's on my to-do list") == "I couldn't open your to-do list."


async def test_todo_add_read_tick_and_undo(ahmad, settings):
    assert await say(ahmad, "Add buy milk to my to-do list.") == "Okay, it's on your to-do list."
    await say(ahmad, "put call Sam on my todo list")
    assert (
        await say(ahmad, "what's on my to-do list") == "You've got 2 things on your list: buy milk, call Sam."
    )
    assert await say(ahmad, "tick off milk") == "Okay, ticked off buy milk."
    assert lines(settings, "todo.md") == ["- [x] buy milk", "- [ ] call Sam"]
    assert await say(ahmad, "what's on my to-do list") == "Just one thing: call Sam."
    assert await say(ahmad, "undo that") == "Okay, taken back."  # the tick
    assert lines(settings, "todo.md") == ["- [ ] buy milk", "- [ ] call Sam"]
    await say(ahmad, "undo that")  # then the newest add
    assert lines(settings, "todo.md") == ["- [ ] buy milk"]


async def test_tick_off_matches_despite_punctuation(ahmad, settings):
    await say(ahmad, "Add call Sam's mum to my to-do list.")
    assert await say(ahmad, "tick off Sam's mum") == "Okay, ticked off call Sam's mum."


async def test_what_the_notes_say_stays_off_the_phone(ahmad):
    await say(ahmad, "Note that the gate code is 4471.")
    trace: dict = {}
    out = [line async for line in ahmad.hear("what's on my to-do list", False, trace)]
    assert out and trace["private"] is True


async def test_tick_off_something_not_there(ahmad):
    await say(ahmad, "add bring milk to my to-do list")
    assert await say(ahmad, "tick off ring") == "I couldn't find ring on your to-do list."
    assert await say(ahmad, "tick off the eggs") == "I couldn't find the eggs on your to-do list."


async def test_undo_leaves_a_line_the_owner_already_changed(ahmad, settings):
    await say(ahmad, "add buy milk to my to-do list")
    (settings.ahmad_work / "notes" / "todo.md").write_text("- [ ] buy oat milk\n")
    assert await say(ahmad, "undo that") == "That's already changed in the file, so I've left it."
    assert lines(settings, "todo.md") == ["- [ ] buy oat milk"]


async def test_undo_never_takes_out_an_identical_line_elsewhere(ahmad, settings):
    await say(ahmad, "add buy milk to my to-do list")
    await say(ahmad, "add buy milk to my to-do list")
    (settings.ahmad_work / "notes" / "todo.md").write_text("- [ ] buy milk\n- [ ] buy oat milk\n")
    assert await say(ahmad, "undo that") == "That's already changed in the file, so I've left it."
    assert lines(settings, "todo.md") == ["- [ ] buy milk", "- [ ] buy oat milk"]


async def test_a_to_do_list_it_cant_read_says_so(ahmad, settings):
    await say(ahmad, "add buy milk to my to-do list")
    with locked(settings.ahmad_work / "notes" / "todo.md"):
        assert await say(ahmad, "what's on my to-do list") == "I couldn't open your to-do list."
        assert await say(ahmad, "tick off milk") == "I couldn't open your to-do list."
    assert lines(settings, "todo.md") == ["- [ ] buy milk"]


async def test_an_undo_that_fails_can_be_said_again(ahmad, settings):
    await say(ahmad, "add buy milk to my to-do list")
    with unwritable(settings.ahmad_work / "notes"):
        assert await say(ahmad, "undo that") == "I couldn't write to your notes folder, so nothing's changed."
    assert await say(ahmad, "undo that") == "Okay, taken back."
    assert lines(settings, "todo.md") == []


async def test_a_folder_it_cant_write_says_so(ahmad, settings):
    notes = settings.ahmad_work / "notes"
    notes.mkdir()
    with unwritable(notes):
        assert (
            await say(ahmad, "note that x")
            == "I couldn't write to your notes folder, so I haven't saved that."
        )
        assert await say(ahmad, "undo that") == "There's nothing I can undo."
