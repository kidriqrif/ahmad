"""One method per kind of action. Each one finds its target and says what it would do, without doing it;
`Target.run` does it. Hands calls the method again before running, so the two must match (section 3)."""

from __future__ import annotations

import contextlib
import math
import os
import re
import secrets
import shutil
import stat
import string
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ahmad.core import win32
from ahmad.hands import rules
from ahmad.hands.rules import Refused

MAX_SCREEN = 4000  # characters of one window. The on-laptop label reads all of it: about 4 per 15 ms
MAX_TEXT = 16000  # characters of a file, the clipboard or a program's output
MAX_ENTRIES = 200
MAX_SHORTCUT = 65536  # bytes of a .url file; a real one holds a few lines
DOCUMENT = 2000  # characters shown of a document's text; other values are cut at 200
CLICKS = ("invoke", "toggle", "select", "expand")
PROGRAMS = (".exe", ".lnk", ".cmd", ".bat", ".appref-ms")
ADDRESS_BARS = {"address and search bar", "address field", "search or enter address"}


@dataclass
class Target:
    summary: str  # what it does, as Ahmad says it; never holds typed text or file contents
    identity: dict  # what must not change between identify and perform
    run: Callable[[threading.Event], str]
    name: str = ""  # these three are what rules.classify() reads
    place: str = ""
    program: str = ""


def cap(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[:limit] + "\n(more not shown)"


def _named(said: object) -> Path:
    """The path as it was said. Relative ones are refused: they'd mean hands' own folder."""
    if not isinstance(said, str) or not said.strip():
        raise Refused("unidentifiable", "I need the path of a file or folder.")
    path = Path(os.path.expandvars(os.path.expanduser(said.strip())))
    if not path.is_absolute():
        raise Refused("unidentifiable", "I need the full path, such as ~/Documents/notes.txt.")
    return path


def full_path(said: object) -> Path:
    """The real file behind what was asked for."""
    path = win32.real_folder(_named(said).resolve())
    # only managers: a folder called Opera or Arc is just a folder
    if any(map(rules.password_manager, path.parts)):
        raise Refused("refused", "I won't go into a password manager's files.")
    return path


def _removable(said: object) -> Path:
    """full_path, for something that will be gone from there: never a drive, the home folder or above."""
    path, named = full_path(said), _named(said)
    if named.is_symlink() or named.is_junction():  # what it points at would go, not the link that was named
        raise Refused("refused", f"{named.name} is only a link to somewhere else, so I'm leaving it alone.")
    home = Path.home().resolve()
    # the files themselves are compared: \\?\C:\Users and \\localhost\C$\Users are C:\Users too
    if path == Path(path.anchor) or (
        path.exists() and any(p.exists() and path.samefile(p) for p in (home, *home.parents))
    ):
        raise Refused("refused", "I won't delete or move a whole drive or your whole home folder.")
    return path


def _discard(part: Path) -> None:
    """Remove a half-made copy of our own."""

    def writable(again: Callable[[str], object], name: str, _: object) -> None:
        with contextlib.suppress(Exception):
            os.chmod(name, stat.S_IWRITE)  # a copy of a read-only file is read-only too
            again(name)

    if part.is_dir():
        shutil.rmtree(part, onexc=writable)
    elif part.exists():
        part.chmod(stat.S_IWRITE)
        part.unlink()


def _drive(path: Path) -> int:
    return path.stat().st_dev


def _move(path: Path, to: Path) -> None:
    """To a name that nothing has. On one drive nothing is copied, so what is open in a program just stays
    where it is. To another drive it is copied first, and that copy is kept if the original would not go."""
    if _drive(path) == _drive(to.parent):
        path.rename(to)
    else:
        shutil.move(path, to)


def _shown(text: str, limit: int) -> str:
    """Text off the screen as one line. Lines are checked before joining: after it, only one can match."""
    if any(map(rules.SECRET_LINE.match, text.splitlines())):
        return rules.KEYS_HIDDEN
    return " ".join(text.split())[:limit]


def _string(args: dict, key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str):
        raise Refused("unidentifiable", f"That needs '{key}' as text.")
    return value


class Kinds:
    def __init__(self, desktop):
        self.desktop = desktop
        self.window_refs: dict[str, int] = {}  # "w1" -> window handle
        self.element_refs: dict[str, tuple] = {}  # "e1" -> (handle, role, name, automation id, nth, of)
        from ahmad.hands.phone import Phone  # it uses what is above

        self.phone = Phone(desktop, self._put)

    def identify(self, kind: str, args: dict) -> Target:
        method = getattr(self, kind.replace(".", "_"), None) if kind.startswith(("see.", "act.")) else None
        if method is None or not isinstance(args, dict):
            raise Refused("unidentifiable", "I don't know how to do that.")
        return method(args)

    # ---- the Android phone on the cable ------------------------------------------------------------------

    def see_phone(self, args: dict) -> Target:
        summary, run = self.phone.see(args)
        return Target(summary, {}, run)

    def act_phone(self, args: dict) -> Target:
        return Target(**self.phone.act(args))

    # ---- windows and what is in them ---------------------------------------------------------------------

    def _ref(self, handle: int) -> str:
        for ref, h in self.window_refs.items():
            if h == handle:
                return ref
        ref = f"w{len(self.window_refs) + 1}"
        self.window_refs[ref] = handle
        return ref

    def _window(self, ref: object):
        handle = self.window_refs.get(ref) if ref else self.desktop.front()
        window = next((w for w in self.desktop.windows() if w.handle == handle), None)
        if window is None:
            raise Refused("unidentifiable", "I can't find that window.")
        if why := rules.never_touch(window.program, window.title):
            raise Refused("refused", f"I'm not touching that: {why}.")
        return window

    def _contents(self, window):
        """The window's controls and, for a browser, its address."""
        elements = self.desktop.elements(window.handle, rules.secret_container)
        address = next((e.value for e in elements if e.role == "edit" and e.name.lower() in ADDRESS_BARS), "")
        if why := rules.never_touch(address=address):
            raise Refused("refused", f"I'm not touching that: {why}.")
        return elements, address

    def see_windows(self, args: dict) -> Target:
        def run(stop: threading.Event) -> str:
            lines = []
            for w in self.desktop.windows():
                hidden = rules.never_touch(w.program, w.title)
                shown = f"({hidden})" if hidden else f"{w.title} [{rules.file_name(w.program)}]"
                lines.append(f"{self._ref(w.handle)}: {shown}")
            return cap("\n".join(lines) or "No windows are open.")

        return Target("list your open windows", {}, run)

    def see_window(self, args: dict) -> Target:
        ref = args.get("window")
        if "element" in args:  # core reads again the window it acted on, which may not be in front any more
            known = self.element_refs.get(args["element"])
            if known is None:
                raise Refused("unidentifiable", "I don't know that control. Read the window again.")
            if all(w.handle != known[0] for w in self.desktop.windows()):
                raise Refused("gone", "That window has gone.")  # core counts only this as closed
            ref = self._ref(known[0])
        window = self._window(ref)

        def run(stop: threading.Event) -> str:
            elements, address = self._contents(window)
            self.element_refs = {}
            alike = Counter((e.role, e.name, e.auto_id) for e in elements)
            seen: dict[tuple, int] = {}
            lines = [f"Window: {window.title} [{rules.file_name(window.program)}]"]
            if address:
                lines.append(f"Address: {address}")
            for e in elements:
                key = (e.role, e.name, e.auto_id)
                nth = seen[key] = seen.get(key, -1) + 1
                limit = DOCUMENT if e.role == "document" else 200
                value = "(password)" if e.password else _shown(e.value, limit)
                if e.role == "text" and not e.can:
                    if e.name.strip():
                        lines.append(f"  {_shown(e.name, 300)}")
                    continue
                if not e.can and not value:
                    continue
                ref = f"e{len(self.element_refs) + 1}"
                self.element_refs[ref] = (window.handle, e.role, e.name, e.auto_id, nth, alike[key])
                label = _shown(e.name, 120)
                lines.append(f"{ref} {e.role} '{label}'" + (f" = '{value}'" if value else ""))
            return cap("\n".join(lines), MAX_SCREEN)

        return Target(
            "read the window", {"program": window.program, "window": window.handle}, run, name=window.title
        )

    def _element(self, args: dict):
        known = self.element_refs.get(args.get("element"))
        if known is None:
            raise Refused("unidentifiable", "I don't know that control. Read the window again.")
        handle, role, name, auto_id, nth, of = known
        window = next((w for w in self.desktop.windows() if w.handle == handle), None)
        if window is None:
            raise Refused("unidentifiable", "That window has gone.")
        if why := rules.never_touch(window.program, window.title):
            raise Refused("refused", f"I'm not touching that: {why}.")
        elements, address = self._contents(window)
        matches = [e for e in elements if (e.role, e.name, e.auto_id) == (role, name, auto_id)]
        if len(matches) != of:  # controls that look alike are told apart only by their order
            raise Refused("unidentifiable", "That window has changed. Read it again.")
        element = matches[nth]
        identity = {
            "program": window.program,
            "window": handle,
            "role": role,
            "name": name,
            "auto_id": auto_id,
            "nth": nth,
            "address": address,
        }
        return element, identity, f"{address} {window.title} {element.where}"

    def act_click(self, args: dict) -> Target:
        element, identity, place = self._element(args)
        if not any(p in element.can for p in CLICKS):
            raise Refused("unidentifiable", "I can't press that one.")
        label = _shown(element.name, 120) or element.role

        def run(stop: threading.Event) -> str:
            self.desktop.click(element)
            return f"Clicked {label}."

        return Target(f"click '{label}'", identity, run, name=element.name, place=place)

    def act_type(self, args: dict) -> Target:
        text = _string(args, "text")
        element, identity, place = self._element(args)
        if "value" not in element.can:
            raise Refused("unidentifiable", "I can't type into that one.")
        label = _shown(element.name, 120) or element.role

        def run(stop: threading.Event) -> str:
            self.desktop.set_value(element, text)
            return f"Typed into {label}."

        return Target(f"type into '{label}'", identity, run, name=element.name, place=place)

    def act_focus(self, args: dict) -> Target:
        window = self._window(args.get("window"))

        def run(stop: threading.Event) -> str:
            self.desktop.focus(window.handle)
            return f"Brought {window.title} to the front."

        identity = {"program": window.program, "window": window.handle}
        return Target(f"switch to {window.title}", identity, run)

    def act_close(self, args: dict) -> Target:
        window = self._window(args.get("window"))

        def run(stop: threading.Event) -> str:
            self.desktop.close(window.handle)
            return f"Asked {window.title} to close."

        identity = {"program": window.program, "window": window.handle}
        return Target(f"close {window.title}", identity, run)

    def act_open(self, args: dict) -> Target:
        said = _string(args, "target").strip()
        found = self.desktop.resolve(said) if said else None  # (what to open, how to say it)
        if found is None:
            raise Refused("unidentifiable", f"I can't find anything called {said}.")
        target, spoken = found
        if target.lower().endswith(".url") and os.path.isfile(target):  # judged by the address it holds
            with open(target, "rb") as f:
                held = f.read(MAX_SHORTCUT + 1)
            lines = held.decode("utf-8", errors="replace").split("\n")
            address = next((x[4:].strip() for x in lines if x[:4].lower() == "url="), "")
            if not address or len(held) > MAX_SHORTCUT:
                raise Refused("unidentifiable", f"I can't tell what {spoken} opens.")
            target = address
        # a password manager found by name is a program here, not an address
        program = target if rules.file_name(target).endswith(PROGRAMS) else ""
        if why := rules.never_touch(program=program, address=target):
            raise Refused("refused", f"I'm not opening that: {why}.")

        def run(stop: threading.Event) -> str:
            self.desktop.open(target)
            return f"Opened {spoken}."

        return Target(f"open {spoken}", {"opens": target}, run)

    # ---- the clipboard, files and programs ---------------------------------------------------------------

    def see_clipboard(self, args: dict) -> Target:
        def run(stop: threading.Event) -> str:
            return cap(self.desktop.clipboard_read() or "The clipboard has no text.")

        return Target("read the clipboard", {}, run)

    def act_clipboard(self, args: dict) -> Target:
        text = _string(args, "text")

        def run(stop: threading.Event) -> str:
            self.desktop.clipboard_write(text)
            return "Copied it to the clipboard."

        return Target("put text on the clipboard", {}, run)

    def see_file(self, args: dict) -> Target:
        path = full_path(args.get("path"))

        def run(stop: threading.Event) -> str:
            if path.is_dir():
                names = sorted(f"{p.name}{os.sep if p.is_dir() else ''}" for p in path.iterdir())
                more = f"\n(and {len(names) - MAX_ENTRIES} more)" if len(names) > MAX_ENTRIES else ""
                return cap(f"Folder {path}:\n" + "\n".join(names[:MAX_ENTRIES]) + more)
            if not path.is_file():
                raise Refused("unidentifiable", f"There is no {path.name} there.")
            with path.open("rb") as f:
                data = f.read(MAX_TEXT * 2)
            if b"\0" in data:
                return f"{path} is not a text file ({path.stat().st_size} bytes)."
            return cap(f"File {path}:\n{data.decode('utf-8-sig', errors='replace')}")

        return Target(f"read {path.name}", {"path": str(path)}, run)

    def _put(
        self, to: Path, make: Callable[[Path], object], undo: Callable[[Path], object], stop: threading.Event
    ) -> None:
        """Make a new thing at `to`. Nothing is overwritten for good: what was there goes to the Recycle Bin,
        and only once the new one is ready beside it, so a failure leaves the old one where it was."""
        if to.is_dir():
            raise Refused("unidentifiable", f"{to.name} is a folder.")
        to.parent.mkdir(parents=True, exist_ok=True)
        # short whatever the destination is called: a long name of its own would not fit
        # and letters only: where a copy is left is said aloud, and long numbers are left out of that
        part = to.with_name(f"~ahmad-{''.join(secrets.choice(string.ascii_lowercase) for _ in range(8))}.tmp")
        if part.exists():
            raise Refused("unidentifiable", f"{part.name} is in the way.")
        try:
            make(part)
            if stop.is_set():  # it was said to have stopped: the old one stays
                raise Refused("halted", "I stopped.")
            if to.exists():
                self.desktop.recycle(to)
            part.rename(to)  # never over anything: Windows refuses
        except BaseException as e:
            with contextlib.suppress(Exception):  # what could not be undone is still there, and is said
                undo(part)
            if part.exists():  # a move that half happened: this may be the only whole copy, so say where
                raise Refused("half_done", f"I couldn't finish that. What was copied is in {part}.") from e
            raise

    def act_file(self, args: dict) -> Target:
        op = args.get("op")
        if op not in ("write", "copy", "move"):
            raise Refused("unidentifiable", "I can write, copy or move a file.")
        path = _removable(args.get("path")) if op == "move" else full_path(args.get("path"))
        if op == "write":
            text = _string(args, "text")

            def write(stop: threading.Event) -> str:
                self._put(path, lambda p: p.write_text(text, encoding="utf-8", newline=""), _discard, stop)
                return f"Wrote {path}."

            return Target(f"write {path.name}", {"op": op, "path": str(path)}, write)
        to = full_path(args.get("to"))
        if to.is_dir():
            to = to / path.name
        # into itself too: a folder copied inside itself would copy its own copy, without end
        if not path.exists() or to.is_relative_to(path):
            raise Refused("unidentifiable", f"I can't {op} {path.name} there.")

        def make(new: Path) -> None:
            if op == "move":
                _move(path, new)
            elif path.is_dir():
                shutil.copytree(path, new)
            else:
                shutil.copy2(path, new)

        def undo(new: Path) -> None:
            if op != "move":
                _discard(new)
            elif not path.exists():  # if any of the source is left, the new one may be the only whole copy
                _move(new, path)

        def transfer(stop: threading.Event) -> str:
            self._put(to, make, undo, stop)
            return f"{'Moved' if op == 'move' else 'Copied'} {path.name} to {to}."

        return Target(f"{op} {path.name}", {"op": op, "path": str(path), "to": str(to)}, transfer)

    def act_delete(self, args: dict) -> Target:
        path = _removable(args.get("path"))
        if not path.exists():
            raise Refused("unidentifiable", f"There is no {path.name} there.")

        def run(stop: threading.Event) -> str:
            self.desktop.recycle(path)
            return f"Moved {path.name} to the Recycle Bin."

        return Target(f"delete {path.name}", {"path": str(path)}, run)

    def act_shell(self, args: dict) -> Target:
        argv = args.get("argv")
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)):
            raise Refused("unidentifiable", "A program needs a list of arguments.")
        if any(rules.tool_name(word) == "adb" for word in re.split(r"[\s;&|()\"'`,]+", " ".join(argv))):
            raise Refused("unidentifiable", "The phone is worked with act.phone, not with adb.")
        cwd = full_path(args.get("cwd") or "~")
        # a program given by its place is looked for from cwd, not from hands' own folder
        program = shutil.which(str(cwd / argv[0]) if os.path.dirname(argv[0]) else argv[0])
        if program is None:
            raise Refused("unidentifiable", f"I can't find a program called {argv[0]}.")
        if rules.vault_tool(program):
            raise Refused("refused", "I'm not running that: it hands out stored passwords.")
        seconds = args.get("seconds", 30)
        if isinstance(seconds, float) and not math.isfinite(seconds):
            raise Refused("unidentifiable", "That needs 'seconds' as a number.")
        seconds = min(max(seconds, 1), 60) if isinstance(seconds, (int, float)) else 30

        def run(stop: threading.Event) -> str:
            code, output = self.desktop.run([program, *argv[1:]], cwd, seconds, stop)
            ended = "was stopped" if code is None else f"ended with code {code}"
            return cap(f"{rules.file_name(program)} {ended}.\n{output}")

        identity = {"program": program, "cwd": str(cwd)}
        return Target(f"run {rules.tool_name(program)}", identity, run, name=" ".join(argv), program=program)
