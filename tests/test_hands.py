"""Hands: the rules, the kinds of action and the pipe service, all against a fake desktop."""

import _winapi
import asyncio
import json
import shutil
import stat
import threading
import time
from pathlib import Path

import pytest
from fakedesktop import Element, FakeDesktop, Window

from ahmad.core import pipes, win32
from ahmad.hands import kinds, rules, service
from ahmad.hands.kinds import Kinds, full_path
from ahmad.hands.rules import Refused
from ahmad.hands.service import BRAKE, Hands
from ahmad.speakable import without_long_numbers

ME = win32.current_sid()
SOMEONE_ELSE = "S-1-5-21-1111111111-2222222222-3333333333-1001"


# ---- rules ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("program", "title", "address"),
    [
        (r"C:\Program Files\Bitwarden\Bitwarden.exe", "", ""),
        ("", "Vault - KeePassXC", ""),
        ("", "", "chrome://password-manager/passwords"),
        ("", "", "about:logins"),
        (r"C:\Windows\System32\consent.exe", "", ""),
        ("", "Windows Security", ""),
    ],
)
def test_the_owners_two_limits(program, title, address):
    assert rules.never_touch(program, title, address)


@pytest.mark.parametrize(
    ("program", "title", "address"),
    [
        (r"C:\Windows\notepad.exe", "notes.txt - Notepad", ""),
        ("", "", "https://example.com/login"),
        (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "Passwords are hard - blog", ""),
    ],
)
def test_nothing_else_is_off_limits(program, title, address):
    assert rules.never_touch(program, title, address) is None


def test_a_password_manager_popup_inside_a_browser_is_skipped():
    assert rules.secret_container("pane", "Bitwarden", "")
    assert rules.secret_container("document", "", "chrome-extension://abc/popup.html")
    assert not rules.secret_container("button", "Bitwarden", "")  # only containers hide what is under them
    assert not rules.secret_container("pane", "Inbox", "")


@pytest.mark.parametrize(
    ("kind", "extra", "expected"),
    [
        ("see.window", {}, "read"),
        ("act.click", {"name": "Save"}, "change"),
        ("act.click", {"name": "Send"}, "send"),
        ("act.click", {"name": "Reply all"}, "send"),
        ("act.click", {"name": "Pay now"}, "spend"),
        ("act.click", {"name": "Place order"}, "spend"),
        ("act.click", {"name": "Next", "place": "https://shop.example/checkout Cart"}, "spend"),
        ("act.click", {"name": "付款"}, "spend"),
        ("act.type", {"name": "Card number"}, "spend"),
        ("act.type", {"name": "Search"}, "change"),
        ("act.shell", {"program": r"C:\x\git.exe", "name": "git status"}, "change"),
        ("act.shell", {"program": r"C:\x\az.cmd", "name": "az vm list"}, "spend"),
        ("act.shell", {"program": r"C:\x\powershell.exe", "name": "powershell -Command aws s3 ls"}, "spend"),
        ("act.open", {}, "change"),
    ],
)
def test_what_a_request_would_do(kind, extra, expected):
    assert rules.classify(kind, **extra) == expected


def test_the_digest_follows_the_target():
    a = rules.digest("act.click", {"element": "e1"}, {"window": 1, "name": "Save"})
    assert a == rules.digest("act.click", {"element": "e1"}, {"name": "Save", "window": 1})
    assert a != rules.digest("act.click", {"element": "e1"}, {"window": 1, "name": "Delete"})
    assert a != rules.digest("act.click", {"element": "e2"}, {"window": 1, "name": "Save"})


# ---- kinds ----------------------------------------------------------------------------------------------


def see(k: Kinds, kind: str, args=None) -> str:
    return k.identify(kind, args or {}).run(threading.Event())


def test_windows_and_controls_are_listed_with_refs():
    k = Kinds(FakeDesktop())
    assert see(k, "see.windows") == "w1: Untitled - Notepad [notepad.exe]\nw2: AHMAD [pythonw.exe]"
    screen = see(k, "see.window")
    assert screen.splitlines()[0] == "Window: Untitled - Notepad [notepad.exe]"
    assert "e1 edit 'Text editor' = 'hello'" in screen
    assert "e2 button 'Save'" in screen
    assert "  Some page text" in screen


def test_a_documents_text_is_shown_longer_than_a_field_value():
    d = FakeDesktop()
    d.screen[1] = [
        Element("document", "Text editor", value="word " * 300),
        Element("edit", "Name", value="a" * 500, can=("value",)),
    ]
    lines = see(Kinds(d), "see.window").splitlines()
    assert len(lines[1]) > 1000 and len(lines[2]) < 300


def test_a_password_is_never_read():
    d = FakeDesktop()
    screen = see(Kinds(d), "see.window")
    assert "hunter2" not in screen and "e5 edit 'Password' = '(password)'" in screen


def test_a_password_manager_window_is_hidden_and_refused():
    d = FakeDesktop()
    d.shown.append(Window(3, "Vault - Bitwarden", r"C:\x\Bitwarden.exe"))
    k = Kinds(d)
    listing = see(k, "see.windows")
    assert "Vault" not in listing and "(that's a password manager)" in listing
    with pytest.raises(Refused) as e:
        k.identify("see.window", {"window": "w3"})
    assert e.value.code == "refused"


def test_a_browser_on_a_password_page_is_refused():
    d = FakeDesktop()
    d.shown[0] = Window(1, "Passwords - Chrome", r"C:\x\chrome.exe")
    d.screen[1] = [Element("edit", "Address and search bar", value="chrome://password-manager/passwords")]
    with pytest.raises(Refused):
        see(Kinds(d), "see.window")


@pytest.mark.parametrize("program", [r"C:\x\msedge.exe", r"C:\x\firefox.exe", r"C:\x\Brave.exe"])
def test_a_window_of_any_browser_but_chrome_is_never_read_or_touched(program):
    d = FakeDesktop()
    d.shown.append(Window(3, "Inbox - Personal Mail", program))
    k = Kinds(d)
    listing = see(k, "see.windows")
    assert "Personal Mail" not in listing and "(Chrome is the only browser I use)" in listing
    for kind in ("see.window", "act.focus", "act.close"):
        with pytest.raises(Refused) as e:
            k.identify(kind, {"window": "w3"})
        assert e.value.code == "refused" and "Chrome" in str(e.value)
    d.shown[2] = Window(3, "Inbox - Support", r"C:\x\chrome.exe")
    assert "Inbox - Support" in see(Kinds(d), "see.windows")


def test_other_browsers_are_not_opened_by_name():
    d = FakeDesktop()
    d.known["edge"] = (r"C:\Windows\SystemApps\msedge.exe", "edge")
    with pytest.raises(Refused) as e:
        Kinds(d).identify("act.open", {"target": "edge"})
    assert e.value.code == "refused"


def test_a_control_must_be_read_before_it_is_clicked():
    k = Kinds(FakeDesktop())
    with pytest.raises(Refused) as e:
        k.identify("act.click", {"element": "e2"})
    assert e.value.code == "unidentifiable"
    see(k, "see.window")
    target = k.identify("act.click", {"element": "e2"})
    assert target.name == "Save" and rules.classify("act.click", name=target.name) == "change"


def test_typing_needs_a_field_and_clicking_needs_a_button():
    d = FakeDesktop()
    k = Kinds(d)
    see(k, "see.window")
    with pytest.raises(Refused):
        k.identify("act.type", {"element": "e2", "text": "x"})  # a button
    with pytest.raises(Refused):
        k.identify("act.click", {"element": "e1"})  # a text field
    see(k, "act.type", {"element": "e1", "text": "new text"})
    assert d.log == [("set_value", "Text editor", "new text")]


def test_a_control_that_moved_is_not_the_one_asked_for():
    d = FakeDesktop()
    k = Kinds(d)
    see(k, "see.window")
    d.screen[1] = [e for e in d.screen[1] if e.name != "Save"]
    with pytest.raises(Refused):
        k.identify("act.click", {"element": "e2"})


def test_open_asks_the_desktop_and_keeps_out_of_password_pages():
    d = FakeDesktop()
    k = Kinds(d)
    assert see(k, "act.open", {"target": "notepad"}) == "Opened notepad."
    assert d.log == [("open", r"C:\Windows\notepad.exe")]
    with pytest.raises(Refused) as e:
        k.identify("act.open", {"target": "nothing like it"})
    assert e.value.code == "unidentifiable"
    with pytest.raises(Refused) as e:
        k.identify("act.open", {"target": "chrome://password-manager/passwords"})
    assert e.value.code == "refused"


def test_files_are_read_whole_paths_only(tmp_path):
    k = Kinds(FakeDesktop())
    (tmp_path / "a.txt").write_text("line one", encoding="utf-8")
    (tmp_path / "b.bin").write_bytes(b"\0\1\2")
    assert "line one" in see(k, "see.file", {"path": str(tmp_path / "a.txt")})
    assert "not a text file" in see(k, "see.file", {"path": str(tmp_path / "b.bin")})
    assert "a.txt" in see(k, "see.file", {"path": str(tmp_path)})
    with pytest.raises(Refused):
        k.identify("see.file", {"path": "relative.txt"})
    with pytest.raises(Refused):
        k.identify("see.file", {"path": str(tmp_path / "KeePass" / "x.kdbx")})


def test_writing_over_a_file_recycles_the_old_one_first(tmp_path):
    d = FakeDesktop()
    k = Kinds(d)
    f = tmp_path / "n.txt"
    f.write_text("old", encoding="utf-8")
    see(k, "act.file", {"op": "write", "path": str(f), "text": "new"})
    assert d.log == [("recycle", str(f))] and f.read_text(encoding="utf-8") == "new"
    [binned] = tmp_path.glob("n.txt.recycled*")
    assert binned.read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize("op", ["write", "copy", "move"])
def test_the_old_file_stays_when_the_new_one_cannot_be_made(tmp_path, monkeypatch, op):
    d = FakeDesktop()
    k = Kinds(d)
    old, source = tmp_path / "old.txt", tmp_path / "source.txt"
    old.write_text("old", encoding="utf-8")
    source.write_text("new", encoding="utf-8")

    def fails(*args, **kw):
        raise OSError("disk full")

    if op == "write":
        monkeypatch.setattr(Path, "write_text", fails)
        args = {"op": op, "path": str(old), "text": "new"}
    else:
        monkeypatch.setattr("shutil.move" if op == "move" else "shutil.copy2", fails)
        args = {"op": op, "path": str(source), "to": str(old)}
    with pytest.raises(OSError):
        see(k, "act.file", args)
    assert old.read_text(encoding="utf-8") == "old" and source.exists() and d.log == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["old.txt", "source.txt"]


@pytest.mark.parametrize("op", ["write", "copy", "move"])
def test_a_stop_while_the_new_file_is_made_keeps_the_old_one(tmp_path, monkeypatch, op):
    d = FakeDesktop()
    k = Kinds(d)
    old, source = tmp_path / "old.txt", tmp_path / "source.txt"
    old.write_text("old", encoding="utf-8")
    source.write_text("new", encoding="utf-8")
    stop = threading.Event()
    owner, name = {"write": (Path, "write_text"), "copy": (shutil, "copy2"), "move": (shutil, "move")}[op]
    real = getattr(owner, name)

    def slow(*args, **kw):  # the owner touches the mouse while this runs
        real(*args, **kw)
        stop.set()

    monkeypatch.setattr(owner, name, slow)
    args = {"op": op, "path": str(old if op == "write" else source)}
    args |= {"text": "new"} if op == "write" else {"to": str(old)}
    with pytest.raises(Refused) as e:
        k.identify("act.file", args).run(stop)
    assert e.value.code == "halted" and d.log == []
    assert old.read_text(encoding="utf-8") == "old" and source.read_text(encoding="utf-8") == "new"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["old.txt", "source.txt"]


@pytest.mark.parametrize("op", ["copy", "move"])
def test_a_file_is_put_over_another_or_put_back(tmp_path, op):
    d = FakeDesktop()
    k = Kinds(d)
    old, source = tmp_path / "old.txt", tmp_path / "source.txt"
    old.write_text("old", encoding="utf-8")
    source.write_text("new", encoding="utf-8")
    d.recycle = lambda path: (_ for _ in ()).throw(OSError("no bin"))
    with pytest.raises(OSError):
        see(k, "act.file", {"op": op, "path": str(source), "to": str(old)})
    assert old.read_text(encoding="utf-8") == "old" and source.read_text(encoding="utf-8") == "new"
    del d.recycle
    see(k, "act.file", {"op": op, "path": str(source), "to": str(old)})
    assert old.read_text(encoding="utf-8") == "new" and source.exists() is (op == "copy")
    [binned] = tmp_path.glob("old.txt.recycled*")
    assert binned.read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize("op", ["copy", "move"])
def test_a_folder_is_never_put_inside_itself(tmp_path, op):
    k = Kinds(FakeDesktop())
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.txt").write_text("x", encoding="utf-8")
    with pytest.raises(Refused):
        k.identify(
            "act.file", {"op": op, "path": str(tmp_path / "src"), "to": str(tmp_path / "src" / "p" / "d")}
        )
    assert [p.name for p in (tmp_path / "src").iterdir()] == ["a.txt"]


@pytest.mark.parametrize(
    "found",
    [r"C:\Program Files\Bitwarden\Bitwarden.exe", r"C:\ProgramData\Start Menu\KeePassXC.lnk"],
)
def test_a_password_manager_found_by_name_is_not_opened(found):
    d = FakeDesktop()
    d.known["vault"] = (found, "vault")
    with pytest.raises(Refused) as e:
        Kinds(d).identify("act.open", {"target": "vault"})
    assert e.value.code == "refused"


def test_a_control_among_lookalikes_is_refused_once_their_number_changes():
    d = FakeDesktop()
    d.screen[1] = [Element("button", "Remove", can=("invoke",)) for _ in range(3)]
    k = Kinds(d)
    see(k, "see.window", {"window": None})
    assert see(k, "act.click", {"element": "e2"}) == "Clicked Remove."
    del d.screen[1][0]  # e1's row goes: "the second Remove" is now what was the third
    with pytest.raises(Refused) as e:
        k.identify("act.click", {"element": "e2"})
    assert e.value.code == "unidentifiable"


def test_delete_goes_to_the_recycle_bin_and_never_a_whole_drive(tmp_path):
    d = FakeDesktop()
    k = Kinds(d)
    f = tmp_path / "gone.txt"
    f.write_text("x", encoding="utf-8")
    assert see(k, "act.delete", {"path": str(f)}) == "Moved gone.txt to the Recycle Bin."
    assert d.log == [("recycle", str(f))] and not f.exists()
    with pytest.raises(Refused):
        k.identify("act.delete", {"path": str(Path.home())})
    with pytest.raises(Refused):
        k.identify("act.delete", {"path": Path(tmp_path).anchor})


def test_nothing_above_the_home_folder_is_deleted_or_moved(tmp_path, monkeypatch):
    home = tmp_path / "users" / "me"
    home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    k = Kinds(FakeDesktop())
    for whole in (home, home.parent, rf"\\?\{home}", rf"\\?\{home.parent}"):
        for kind, args in (
            ("act.delete", {}),
            ("act.file", {"op": "move", "to": str(tmp_path / "elsewhere")}),
        ):
            with pytest.raises(Refused) as e:
                k.identify(kind, {"path": str(whole), **args})
            assert e.value.code == "refused"


def test_shell_runs_a_program_and_refuses_a_vault_tool(monkeypatch):
    d = FakeDesktop()
    k = Kinds(d)
    monkeypatch.setattr("shutil.which", lambda name: rf"C:\tools\{name}.exe")
    out = see(k, "act.shell", {"argv": ["git", "status"], "cwd": "~"})
    assert out.startswith("git.exe ended with code 0.") and d.log[0][1][1:] == ["status"]
    with pytest.raises(Refused):
        k.identify("act.shell", {"argv": ["bw", "list", "items"]})
    with pytest.raises(Refused):
        k.identify("act.shell", {"argv": "git status"})  # a list, never a shell string


def test_an_unknown_kind_is_refused():
    k = Kinds(FakeDesktop())
    for kind in ("act.key", "act.shell.x", "delete", "__class__"):
        with pytest.raises(Refused):
            k.identify(kind, {})


# ---- the service ----------------------------------------------------------------------------------------


def do(h: Hands, kind: str, args=None, **over):
    args = args or {}
    info = h.handle({"op": "identify", "kind": kind, "args": args}, threading.Event())
    msg = {"op": "perform", "kind": kind, "args": args, "digest": info["digest"], "expires": time.time() + 9}
    return h.handle({**msg, "level": 2, **over}, threading.Event())


def test_perform_needs_the_digest_identify_gave():
    h = Hands(FakeDesktop(), {ME})
    assert do(h, "see.windows")["class"] == "read"
    with pytest.raises(Refused) as e:
        do(h, "see.windows", digest="0" * 64)
    assert e.value.code == "mismatch"


def test_perform_expires_and_cannot_be_dated_far_ahead():
    h = Hands(FakeDesktop(), {ME})
    for when in (time.time() - 1, time.time() + 60, "soon", None):
        with pytest.raises(Refused) as e:
            do(h, "see.windows", expires=when)
        assert e.value.code == "expired"


def test_level_three_and_odd_levels_are_refused_and_nothing_runs():
    d = FakeDesktop()
    h = Hands(d, {ME})
    for level in (3, 4, "1", None, True):
        with pytest.raises(Refused):
            do(h, "act.clipboard", {"text": "x"}, level=level)
    assert d.log == []


def test_send_and_spend_are_refused_in_v0():
    d = FakeDesktop()
    h = Hands(d, {ME})
    do(h, "see.window")
    for element, cls in (("e3", "send"), ("e4", "spend")):
        asked = {"op": "identify", "kind": "act.click", "args": {"element": element}}
        assert h.handle(asked, threading.Event())["class"] == cls
        with pytest.raises(Refused) as e:
            do(h, "act.click", {"element": element})
        assert e.value.code == cls
    assert d.log == []


def test_a_stopped_task_does_nothing_more():
    h = Hands(FakeDesktop(), {ME})
    stop = threading.Event()
    stop.set()
    info = h.handle({"op": "identify", "kind": "see.windows", "args": {}}, stop)
    msg = {"op": "perform", "kind": "see.windows", "args": {}, "digest": info["digest"], "level": 1}
    with pytest.raises(Refused) as e:
        h.handle({**msg, "expires": time.time() + 5}, stop)
    assert e.value.code == "halted"


def test_a_runaway_loop_of_changes_is_braked():
    h = Hands(FakeDesktop(), {ME})
    for _ in range(BRAKE):
        do(h, "act.clipboard", {"text": "x"})
    with pytest.raises(Refused) as e:
        do(h, "act.clipboard", {"text": "x"})
    assert e.value.code == "brake"
    assert do(h, "see.windows")["class"] == "read"  # reading is not braked


async def _connect(address):
    return await pipes.connect(address, limit=256 * 1024)


async def _ask(r, w, **msg):
    w.write(json.dumps(msg).encode() + b"\n")
    await w.drain()
    return json.loads(await asyncio.wait_for(r.readline(), 5))


async def test_the_pipe_serves_core_and_a_new_connection_replaces_the_old(settings):
    d = FakeDesktop()
    h = Hands(d, {ME})
    async with await pipes.serve(settings.ahmad_hands_pipe, h.on_client, allow=ME, limit=64 * 1024):
        r, w = await _connect(settings.ahmad_hands_pipe)
        assert (await _ask(r, w, id=1, op="hello"))["ok"] is True
        info = await _ask(r, w, id=2, op="identify", kind="act.clipboard", args={"text": "zebra"})
        assert info["ok"] and info["class"] == "change" and "zebra" not in json.dumps(info)
        done = await _ask(
            r, w, id=3, op="perform", kind="act.clipboard", args={"text": "zebra"},
            digest=info["digest"], expires=time.time() + 9, level=2,
        )  # fmt: skip
        assert done["ok"] and d.clipboard == "zebra"
        # a new connection from core replaces the old one, which is stopped and closed
        r2, w2 = await _connect(settings.ahmad_hands_pipe)
        assert (await _ask(r2, w2, id=1, op="hello"))["ok"] is True
        assert await asyncio.wait_for(r.readline(), 5) == b""
        w2.close()
        w.close()


async def test_a_client_that_is_not_core_gets_nothing(settings):
    h = Hands(FakeDesktop(), {SOMEONE_ELSE})
    async with await pipes.serve(settings.ahmad_hands_pipe, h.on_client, allow=ME, limit=64 * 1024):
        r, w = await _connect(settings.ahmad_hands_pipe)
        w.write(b'{"id":1,"op":"identify","kind":"see.windows","args":{}}\n')
        await w.drain()
        assert await asyncio.wait_for(r.readline(), 5) == b""
        w.close()


async def test_halt_stops_a_running_program(settings, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: rf"C:\tools\{name}.exe")
    d = FakeDesktop()
    d.run_blocks = True
    h = Hands(d, {ME})
    async with await pipes.serve(settings.ahmad_hands_pipe, h.on_client, allow=ME, limit=64 * 1024):
        r, w = await _connect(settings.ahmad_hands_pipe)
        await _ask(r, w, id=1, op="hello")
        args = {"argv": ["git", "log"]}
        info = await _ask(r, w, id=2, op="identify", kind="act.shell", args=args)
        w.write(
            json.dumps(
                {
                    "id": 3,
                    "op": "perform",
                    "kind": "act.shell",
                    "args": args,
                    "digest": info["digest"],
                    "expires": time.time() + 9,
                    "level": 2,
                }  # fmt: skip
            ).encode()
            + b"\n"
        )
        await w.drain()
        loop = asyncio.get_running_loop()
        assert await loop.run_in_executor(None, d.started.wait, 5)
        w.write(b'{"id":4,"op":"halt"}\n')
        await w.drain()
        replies = [json.loads(await asyncio.wait_for(r.readline(), 5)) for _ in range(2)]
        assert {m["id"] for m in replies} == {3, 4}
        assert next(m for m in replies if m["id"] == 3)["error"] == "halted"
        assert await loop.run_in_executor(None, d.ended.wait, 5) and d.saw_stop  # the worker did stop
        w.close()


async def test_work_dropped_with_stuck_threads_still_gets_a_reply(settings):
    d = FakeDesktop()
    h = Hands(d, {ME})
    gate = threading.Event()
    h.pool.submit(gate.wait, 5)  # the only worker is busy, so the next request queues behind it
    async with await pipes.serve(settings.ahmad_hands_pipe, h.on_client, allow=ME, limit=64 * 1024):
        r, w = await _connect(settings.ahmad_hands_pipe)
        w.write(b'{"id":1,"op":"identify","kind":"see.windows","args":{}}\n')
        await w.drain()
        await asyncio.sleep(0.2)
        before = h.kinds
        h._abandon()
        reply = json.loads(await asyncio.wait_for(r.readline(), 5))
        assert reply["id"] == 1 and reply["error"] == "failed"
        assert h.kinds is not before  # whatever the stuck thread writes later is not read
        gate.set()
        w.close()


def test_desktop_means_the_one_windows_shows(tmp_path, monkeypatch):
    home, shown = tmp_path / "home", tmp_path / "home" / "OneDrive" / "Desktop"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(win32, "known_folder", lambda name: shown if name == "Desktop" else None)
    for said in ("~/Desktop/a.txt", r"%USERPROFILE%\desktop\a.txt", str(home / "Desktop" / "a.txt")):
        assert full_path(said) == shown.resolve() / "a.txt", said
    assert full_path("~/Desktop") == shown.resolve()
    assert full_path("~/notes.txt") == (home / "notes.txt").resolve()
    assert full_path("~/Documents/a.txt") == (home / "Documents" / "a.txt").resolve()  # not moved


@pytest.mark.parametrize("role", ["document", "text", "listitem"])
def test_keys_on_screen_are_not_shown(role):
    d = FakeDesktop()
    keys = "# prod\rDB_PASSWORD=hunter2hunter2\n" + "x" * 3000
    shown = {"name": keys} if role != "document" else {"name": "Editor", "value": keys}
    d.screen[1] = [Element(role, can=("invoke",), **shown), Element("button", "Save", can=("invoke",))]
    k = Kinds(d)
    screen = see(k, "see.window")
    assert "hunter2" not in screen and "(holds keys, not shown)" in screen and "'Save'" in screen
    assert "hunter2" not in see(k, "act.click", {"element": "e1"})


@pytest.mark.parametrize(
    "target",
    [r"C:\Menu\Microsoft Edge.lnk", r"C:\Menu\Firefox.lnk", r"C:\Menu\Opera Browser.lnk", "microsoft-edge:"],
)
def test_another_browser_is_not_opened_by_shortcut_or_scheme(target):
    d = FakeDesktop()
    d.known["it"] = (target, "it")
    with pytest.raises(Refused) as e:
        Kinds(d).identify("act.open", {"target": "it"})
    assert e.value.code == "refused"


def test_only_browser_shortcuts_are_refused():
    for name in ("Opera House Tickets", "Archive", "Arc Studio", "Google Chrome"):
        assert rules.never_touch(program=rf"C:\Menu\{name}.lnk") is None, name


def test_a_folder_named_like_a_browser_is_just_a_folder(tmp_path):
    for name in ("Opera", "Brave", "arc"):
        assert full_path(str(tmp_path / name / "a.txt")).name == "a.txt"


@pytest.mark.parametrize("seconds", [float("nan"), float("inf")])
def test_seconds_must_be_a_real_number(monkeypatch, seconds):
    monkeypatch.setattr("shutil.which", lambda name: rf"C:\tools\{name}.exe")
    with pytest.raises(Refused):
        Kinds(FakeDesktop()).identify("act.shell", {"argv": ["git"], "seconds": seconds})


def test_a_folder_copy_that_fails_leaves_nothing_behind(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()

    def half(source, to):
        to.mkdir()
        (to / "a.txt").write_text("x", encoding="utf-8")
        raise OSError("disk full")

    monkeypatch.setattr("shutil.copytree", half)
    args = {"op": "copy", "path": str(tmp_path / "src"), "to": str(tmp_path / "new")}
    with pytest.raises(OSError):
        see(Kinds(FakeDesktop()), "act.file", args)
    assert [p.name for p in tmp_path.iterdir()] == ["src"]


def test_a_move_that_half_happens_says_where_the_copy_is(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.txt").write_text("x", encoding="utf-8")

    def keeps_the_source(path, to):
        shutil.copytree(path, to)
        raise PermissionError("in use")

    monkeypatch.setattr("shutil.move", keeps_the_source)
    args = {"op": "move", "path": str(source), "to": str(tmp_path / "new")}
    with pytest.raises(Refused) as e:
        see(Kinds(FakeDesktop()), "act.file", args)
    [part] = tmp_path.glob("~ahmad-*")
    assert str(part) in str(e.value) and source.exists()


def test_a_file_that_is_open_stays_and_leaves_no_copy(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("x", encoding="utf-8")
    args = {"op": "move", "path": str(source), "to": str(tmp_path / "new.txt")}
    with source.open(encoding="utf-8"), pytest.raises(OSError):
        see(Kinds(FakeDesktop()), "act.file", args)
    assert [p.name for p in tmp_path.iterdir()] == ["source.txt"]


def test_opening_nothing_is_refused():
    d = FakeDesktop()
    d.known[""] = (r"C:\x\Run.lnk", "")
    with pytest.raises(Refused) as e:
        Kinds(d).identify("act.open", {"target": " "})
    assert e.value.code == "unidentifiable"


@pytest.mark.parametrize("there", [True, False])
async def test_a_copy_that_runs_out_of_time_is_never_put_there(settings, tmp_path, monkeypatch, there):
    old, source = tmp_path / "old.txt", tmp_path / "source.txt"
    if there:
        old.write_text("old", encoding="utf-8")
    source.write_text("new", encoding="utf-8")
    real, gate, ended = shutil.copy2, threading.Event(), threading.Event()

    def slow(*args):
        gate.wait(5)
        real(*args)

    def undone(part):
        real_discard(part)
        ended.set()

    real_discard = kinds._discard
    monkeypatch.setattr("shutil.copy2", slow)
    monkeypatch.setattr(kinds, "_discard", undone)
    monkeypatch.setitem(service.SECONDS, "act.file", 0.2)
    d = FakeDesktop()
    h = Hands(d, {ME})
    async with await pipes.serve(settings.ahmad_hands_pipe, h.on_client, allow=ME, limit=64 * 1024):
        r, w = await _connect(settings.ahmad_hands_pipe)
        args = {"op": "copy", "path": str(source), "to": str(old)}
        info = await _ask(r, w, id=1, op="identify", kind="act.file", args=args)
        done = await _ask(
            r, w, id=2, op="perform", kind="act.file", args=args,
            digest=info["digest"], expires=time.time() + 9, level=2,
        )  # fmt: skip
        assert done["error"] == "no_answer"
        gate.set()
        assert await asyncio.get_running_loop().run_in_executor(None, ended.wait, 5)
        assert d.log == [] and (old.read_text(encoding="utf-8") == "old" if there else not old.exists())
        w.close()
    assert not list(tmp_path.glob("~ahmad-*"))


def test_a_link_is_not_deleted_or_moved_in_place_of_what_it_points_at(tmp_path):
    (tmp_path / "real").mkdir()
    _winapi.CreateJunction(str(tmp_path / "real"), str(tmp_path / "link"))
    k = Kinds(FakeDesktop())
    for kind, args in (("act.delete", {}), ("act.file", {"op": "move", "to": str(tmp_path / "new")})):
        with pytest.raises(Refused) as e:
            k.identify(kind, {"path": str(tmp_path / "link"), **args})
        assert e.value.code == "refused"


def test_text_is_written_exactly_as_given(tmp_path):
    f = tmp_path / "a.txt"
    see(Kinds(FakeDesktop()), "act.file", {"op": "write", "path": str(f), "text": "a\r\nb\n"})
    assert f.read_bytes() == b"a\r\nb\n"


def test_a_program_given_by_its_place_is_found_from_the_folder_asked_for(tmp_path):
    (tmp_path / "build.cmd").write_text("", encoding="utf-8")
    d = FakeDesktop()
    see(Kinds(d), "act.shell", {"argv": [r".\build.cmd"], "cwd": str(tmp_path)})
    assert Path(d.log[0][1][0]).resolve() == (tmp_path / "build.cmd").resolve()


def test_a_web_shortcut_is_judged_by_the_address_in_it(tmp_path):
    d = FakeDesktop()
    f = tmp_path / "link.url"
    d.known["link"] = (str(f), "link")
    f.write_text("[InternetShortcut]\nURL=https://example.com/a\n", encoding="utf-8")
    assert Kinds(d).identify("act.open", {"target": "link"}).identity == {"opens": "https://example.com/a"}
    for held in (
        "URL=microsoft-edge:https://example.com",
        "URL=file:///C:/Program Files/Bitwarden.exe",
        "nothing",
        "URL=https://example.com/" + " " * 200_000 + "x",  # at once, not after minutes of matching
    ):
        f.write_text(held, encoding="utf-8")
        with pytest.raises(Refused):
            Kinds(d).identify("act.open", {"target": "link"})


def test_hands_starts_over_after_too_many_stuck_calls():
    restarted = []
    h = Hands(FakeDesktop(), {ME}, restart=lambda: restarted.append(1))
    for _ in range(service.HUNG_LIMIT):
        assert not restarted
        h._abandon()
    assert restarted == [1]


def test_a_file_moved_away_is_kept_when_another_program_makes_a_new_one(tmp_path, monkeypatch):
    source, real = tmp_path / "source.txt", shutil.move
    source.write_text("the only copy", encoding="utf-8")

    def and_a_new_one(path, to):
        real(path, to)
        source.write_text("something else", encoding="utf-8")
        (tmp_path / "new.txt").mkdir()  # so the last step fails

    monkeypatch.setattr("shutil.move", and_a_new_one)
    monkeypatch.setattr(FakeDesktop, "recycle", lambda self, path: None)
    args = {"op": "move", "path": str(source), "to": str(tmp_path / "new.txt")}
    with pytest.raises(Refused) as e:
        see(Kinds(FakeDesktop()), "act.file", args)
    [part] = tmp_path.glob("~ahmad-*")
    assert e.value.code == "half_done" and str(part) in str(e.value)
    assert part.read_text("utf-8") == "the only copy" and source.read_text("utf-8") == "something else"


def test_a_copy_is_kept_when_another_program_replaced_the_file_that_would_not_go(tmp_path, monkeypatch):
    source = tmp_path / "source.txt"
    source.write_text("the only copy", encoding="utf-8")

    def copied_then_replaced(path, to):  # another drive: copied first, and then not removed
        shutil.copy2(path, to)
        (tmp_path / "theirs").write_text("something else", encoding="utf-8")
        (tmp_path / "theirs").replace(path)
        raise PermissionError("in use")

    monkeypatch.setattr("shutil.move", copied_then_replaced)
    args = {"op": "move", "path": str(source), "to": str(tmp_path / "new.txt")}
    with pytest.raises(Refused) as e:
        see(Kinds(FakeDesktop()), "act.file", args)
    [part] = tmp_path.glob("~ahmad-*")
    assert e.value.code == "half_done" and str(part) in str(e.value)
    assert part.read_text("utf-8") == "the only copy" and source.read_text("utf-8") == "something else"


def test_a_move_that_cannot_be_undone_says_where_the_copy_is(tmp_path, monkeypatch):
    source, real = tmp_path / "source.txt", shutil.move
    source.write_text("the only copy", encoding="utf-8")
    (tmp_path / "new.txt").write_text("old", encoding="utf-8")

    def there_but_not_back(path, to):
        if to == source:
            raise PermissionError("in use")
        real(path, to)

    def no_bin(self, path):
        raise OSError("no")

    monkeypatch.setattr("shutil.move", there_but_not_back)
    monkeypatch.setattr(FakeDesktop, "recycle", no_bin)
    args = {"op": "move", "path": str(source), "to": str(tmp_path / "new.txt")}
    with pytest.raises(Refused) as e:
        see(Kinds(FakeDesktop()), "act.file", args)
    [part] = tmp_path.glob("~ahmad-*")
    assert e.value.code == "half_done" and part.read_text("utf-8") == "the only copy"
    assert part.name in without_long_numbers(str(e.value))


@pytest.mark.parametrize("folder", [False, True])
def test_a_copy_of_a_read_only_file_is_not_left_behind(tmp_path, folder):
    part = tmp_path / "part"
    file = part / "a.txt" if folder else part
    file.parent.mkdir(exist_ok=True)
    file.write_text("x", encoding="utf-8")
    file.chmod(stat.S_IREAD)
    kinds._discard(part)
    assert not part.exists()


def test_the_original_cannot_be_replaced_while_its_copy_is_removed(tmp_path, monkeypatch):
    source, real, tried = tmp_path / "source.txt", kinds._discard, []
    source.write_text("the original", encoding="utf-8")
    (tmp_path / "theirs").write_text("something else", encoding="utf-8")

    def copied_only(path, to):
        shutil.copy2(path, to)
        raise PermissionError("in use")

    def another_program_first(part):
        with pytest.raises(PermissionError):
            (tmp_path / "theirs").replace(source)
        tried.append(1)
        real(part)

    monkeypatch.setattr("shutil.move", copied_only)
    monkeypatch.setattr(kinds, "_discard", another_program_first)
    args = {"op": "move", "path": str(source), "to": str(tmp_path / "new.txt")}
    with pytest.raises(PermissionError):
        see(Kinds(FakeDesktop()), "act.file", args)
    assert tried and source.read_text("utf-8") == "the original" and not list(tmp_path.glob("~ahmad-*"))


def test_a_file_that_is_still_written_to_leaves_no_copy(tmp_path, monkeypatch):
    source = tmp_path / "rec.log"
    source.write_text("one", encoding="utf-8")

    def copied_while_it_grew(path, to):
        shutil.copy2(path, to)
        with path.open("a", encoding="utf-8") as f:
            f.write(" two")
        raise PermissionError("in use")

    monkeypatch.setattr("shutil.move", copied_while_it_grew)
    args = {"op": "move", "path": str(source), "to": str(tmp_path / "new.log")}
    with pytest.raises(PermissionError):
        see(Kinds(FakeDesktop()), "act.file", args)
    assert [p.name for p in tmp_path.iterdir()] == ["rec.log"] and source.read_text("utf-8") == "one two"


@pytest.mark.parametrize("now", ["", "the o", "something else entirely"])
def test_a_copy_is_kept_when_the_file_that_would_not_go_was_rewritten(tmp_path, monkeypatch, now):
    source = tmp_path / "source.txt"
    source.write_text("the only copy", encoding="utf-8")

    def copied_then_rewritten(path, to):
        shutil.copy2(path, to)
        path.write_text(now, encoding="utf-8")  # in place: it is the same file to Windows
        raise PermissionError("in use")

    monkeypatch.setattr("shutil.move", copied_then_rewritten)
    args = {"op": "move", "path": str(source), "to": str(tmp_path / "new.txt")}
    with pytest.raises(Refused) as e:
        see(Kinds(FakeDesktop()), "act.file", args)
    [part] = tmp_path.glob("~ahmad-*")
    assert e.value.code == "half_done" and part.name in str(e.value)
    assert part.read_text("utf-8") == "the only copy"
