"""The owner's Android phone, plugged into the laptop: read and worked through Google's adb.

`see.phone` reads the screen as text, `act.phone` does one thing on it. Nothing here opens a port or puts an
app on the phone. Section "The Android phone" of spec/SPEC-ahmad-hands.md."""

from __future__ import annotations

import json
import re
import shlex
import threading
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ahmad.hands import rules
from ahmad.hands.kinds import _discard, _shown, cap, full_path
from ahmad.hands.rules import Refused

MAX_SCREEN = 12000  # characters: what is at the bottom, such as Send, must fit after a long chat
MAX_DUMP = 2_000_000
MAX_TYPED = 1000
# down starts above where the keyboard is
SCROLLS = {"down": (0.5, 0.55, 0.5, 0.15), "up": (0.5, 0.3, 0.5, 0.75),
           "right": (0.85, 0.5, 0.15, 0.5), "left": (0.15, 0.5, 0.85, 0.5)}  # fmt: skip
KEYS = {
    "back": 4, "home": 3, "recents": 187, "enter": 66, "wake": 224, "sleep": 223, "volume up": 24,
    "volume down": 25, "mute": 164, "play pause": 85, "next": 87, "previous": 88, "camera": 27,
}  # fmt: skip
_FILE = "/data/local/tmp/ahmad-screen.xml"  # not on the shared storage, where apps could read it
# a screen that is off, or a lock screen without a code, is opened first
_WAKE = (
    "dumpsys power | grep -q mWakefulness=Awake || { input keyevent 224; sleep 1; }; "
    "dumpsys window policy | grep -q ' showing=true' && { wm dismiss-keyguard; sleep 1; }; "
)
_READ = (
    f"{_WAKE}rm -f {_FILE}; uiautomator dump --compressed {_FILE} >/dev/null 2>&1; cat {_FILE}; rm -f {_FILE}"
)
_APPS = (
    "cmd package query-activities --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
)
_PACKAGE = re.compile(r"[A-Za-z]\w*(?:\.\w+)+")
_ADDRESS = re.compile(r"(?:https?|geo|tel|sms|smsto|mailto|market):\S+", re.I)
_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
# these press the screen with no look at what is pressed: that is what tap, type and press are for
_BLIND = re.compile(r"\b(?:input|monkey|sendevent|uiautomator)\b")
_RESETS = re.compile(
    r"MASTER_CLEAR|FACTORY_RESET|wipe[_ -]?(?:data|user)|reboot\s+recovery|--wipe|\bmkfs|\bdd\b.*\bof=/dev/",
    re.I,
)
# deletes for good, wherever it stands in a command, once quotes and backslashes are out of it
_DELETES = re.compile(r"(?<![\w-])(?:rm|rmdir|unlink|shred|truncate|dd)(?![\w-])|-delete\b")
# where files may be deleted, spelled out in full, and what is named inside it
_STORAGE = re.compile(
    r"/(?:sdcard|storage/(?:emulated/\d+|self/primary|[\dA-Fa-f]{4}-[\dA-Fa-f]{4})|data/local/tmp)/(.+)"
)
# a page to pay on, by a title of its own: "Payment received thanks" in a chat is none
_PAY_PAGE = re.compile(
    r"(?:secure |review and |confirm )?(?:check ?out|pay|payments?(?: methods?| details)?"
    r"|billing(?: address| details)?)[\s\d(),.$s]*",
    re.I,
)


# a label that counts down. Any other number can be what tells two things apart: "Item 1", "Item 2"
_COUNTS = re.compile(r"\b(?:skip|wait|resend|retry|try again|close|continue)\b\D*\d+\D*$", re.I)


def plain_delete(command: str) -> bool:
    """Whether all it does is `rm` with full paths, each of something named. What a cleverer command would
    delete can't be told from its words, so only this form is let through."""
    if re.search(r"[;&|\n`$(){}<>#~]|\\[^ ]", command):
        return False
    try:
        program, *rest = shlex.split(command)
    except ValueError:
        return False
    paths = [x for x in rest if not re.fullmatch(r"-[rRf]+", x)]
    return program == "rm" and bool(paths) and all(map(_named, paths))


def _named(path: str) -> bool:
    """Something inside the storage, not all of it: "/sdcard/Download/*" but not "/sdcard/*"."""
    inside = _STORAGE.fullmatch(re.sub(r"/+", "/", path).rstrip("/"))
    parts = inside[1].split("/") if inside else []
    # a wildcard without two letters or digits together beside it matches nearly anything
    loose = [
        bool(re.search(r"[*?\[]", x)) and not re.search(r"\w\w", re.sub(r"\[.*?\]", "*", x)) for x in parts
    ]
    while loose and loose[-1]:
        loose.pop()
    return bool(loose) and not any(loose) and not {".", ".."} & set(parts)


@dataclass(frozen=True)
class Item:
    """One thing on the screen. `key` finds it again on a later read; its place may have moved."""

    key: tuple  # (package, role, label, resource id)
    can: tuple
    value: str
    chosen: str
    password: bool
    box: tuple[int, int, int, int]
    focused: bool = False

    @property
    def middle(self) -> str:
        a, b, c, d = self.box
        return f"{(a + c) // 2} {(b + d) // 2}"

    @property
    def judged(self) -> str:
        """The words that say whether pressing it pays. Not those of a row that only shows a message in it."""
        _, role, label, place = self.key
        if rules.is_price(label):  # alone: with the name of the control after it, it is no price any more
            return label
        words = label if role.endswith(("Button", "EditText")) or len(label.split()) <= 4 else ""
        return f"{words} {place.replace('_', ' ')}".strip()


def _said(node: ET.Element) -> str:
    """The node's own words, or those of what is in it: a row of a list is pressed as one."""
    if node.get("password") == "true":
        return ""
    own = " ".join(x for x in (node.get("content-desc"), node.get("text")) if x)
    if own:
        return own
    inner = (_said(n) for n in node if n.get("clickable") != "true")
    return " ".join(x for x in inner if x)


def around(found: list[Item | str], key: tuple, nth: int) -> list:
    """What stands between the look-alike before it and the nth of them: which row a "Delete" belongs to."""
    at = [i for i, x in enumerate(found) if isinstance(x, Item) and x.key == key]
    before = found[at[nth - 1] + 1 if nth else 0 : at[nth]]
    return [x if isinstance(x, str) else x.key for x in before or found]


def _still(text: str) -> str:
    return re.sub(r"\d+", "#", text)


def read(dump: str) -> tuple[str, list[Item | str]]:
    """(the package in front, what is on the screen from top to bottom)"""
    start, end = dump.find("<?xml"), dump.rfind("</hierarchy>")
    try:
        root = ET.fromstring(dump[start : end + len("</hierarchy>")].encode())  # noqa: S314 (expat caps entities)
    except (ET.ParseError, ValueError):
        raise Refused(
            "unidentifiable", "I couldn't read the phone's screen. Something on it may be moving."
        ) from None
    found: list[Item | str] = []
    tops = [n for n in root if n.tag == "node"]
    package = tops[0].get("package", "") if tops else ""

    def walk(node: ET.Element, told: bool) -> None:
        role = node.get("class", "").rsplit(".", 1)[-1]
        box = _BOUNDS.match(node.get("bounds", ""))
        is_field = role.endswith(("EditText", "AutoCompleteTextView"))
        can = tuple(
            name
            for name, on in (
                ("tap", node.get("clickable") == "true" or node.get("checkable") == "true"),
                ("hold", node.get("long-clickable") == "true"),
                ("type", is_field),
            )
            if on
        )
        label = _said(node)
        secret = node.get("password") == "true"
        if can and box and node.get("enabled") != "false":
            place = node.get("resource-id", "").rsplit("/", 1)[-1]
            value = ""
            if is_field:  # what is typed in it changes, so it is no part of what it is called
                label, value = node.get("content-desc") or "", node.get("text", "")
            chosen = (
                "on" if node.get("checked") == "true" else "off" if node.get("checkable") == "true" else ""
            )
            chosen = "selected" if node.get("selected") == "true" else chosen
            key = (node.get("package", ""), role, "" if secret else label, place)
            focused = node.get("focused") == "true"
            found.append(Item(key, can, value, chosen, secret, tuple(map(int, box.groups())), focused))
            told = True
        elif not told and (own := " ".join(x for x in (node.get("content-desc"), node.get("text")) if x)):
            found.append("(password)" if secret else own)
        for inner in node:
            walk(inner, told)

    for top in tops:
        walk(top, False)
    return package, found


class Phone:
    def __init__(self, desktop, put: Callable):
        self.desktop, self.put = desktop, put  # Kinds._put: nothing on the laptop is overwritten for good
        self.refs: dict[str, tuple] = {}  # "p1" -> (key, which look-alike, how many, around it)
        self.items: dict[str, Item] = {}
        self.place = ""

    def _adb(
        self, stop: threading.Event, *args: str, seconds: float = 25, limit: int = 20000
    ) -> tuple[int, str]:
        program = self.desktop.adb()
        if program is None:
            raise Refused("failed", "The laptop has no Android tools, so I can't reach the phone.")
        # -d: the one on the cable, never an emulator or one over the network
        code, output = self.desktop.run([program, "-d", *args], Path.home(), seconds, stop, limit)
        if code is None:
            raise Refused("halted" if stop.is_set() else "no_answer", "The phone took too long to answer.")
        if code and "unauthorized" in output:
            raise Refused("failed", "The phone is asking whether to trust this laptop. Tap allow on it.")
        if code and re.search(r"no devices|device offline|device '[^']*' not found|device still", output):
            raise Refused(
                "failed", "I can't find the phone. Check that it's plugged in, with USB debugging on."
            )
        if code and "more than one device" in output:
            raise Refused("failed", "There are two phones plugged in, so I can't tell which one you mean.")
        return code, output.replace("\r\n", "\n")

    def _screen(self, stop: threading.Event) -> tuple[str, list[Item | str]]:
        _, dump = self._adb(stop, "shell", _READ, limit=MAX_DUMP)
        package, found = read(dump)
        if any(rules.phone_vault(x.key[0]) for x in found if isinstance(x, Item)) or rules.phone_vault(
            package
        ):
            raise Refused("refused", "I'm not touching that: that's a password manager.")
        return package, found

    @staticmethod
    def _place(package: str, found: list[Item | str]) -> str:
        """What says whether this is a page to pay on: the app, and a title that says so."""
        return " ".join(
            [package, *(x for x in found if isinstance(x, str) and _PAY_PAGE.fullmatch(x.strip()))]
        )

    # ---- reading -----------------------------------------------------------------------------------------

    def see(self, args: dict) -> tuple[str, Callable[[threading.Event], str]]:
        if args.get("apps"):
            return "list the phone's apps", self._list_apps
        if app := args.get("notices"):
            if not isinstance(app, str) or not _PACKAGE.fullmatch(app):
                raise Refused("unidentifiable", "I need the app's package name.")
            return "check the phone's notifications", lambda stop: self._notices(app, stop)
        if args.get("raw"):  # for core's own use: carousell.py
            return "read the phone's screen", lambda stop: self._show(stop, raw=True)
        return "read the phone's screen", self._show

    def _notices(self, app: str, stop: threading.Event) -> str:
        """Which notifications the app has now, and since when. Not what they say."""
        command = "dumpsys notification | grep -E 'NotificationRecord\\(|mUpdateTimeMs=|mCreationTimeMs='"
        _, out = self._adb(stop, "shell", command, limit=100_000)
        kept, ours = [], False
        for line in out.splitlines():
            if "NotificationRecord(" in line:
                ours = f"pkg={app} " in line
            elif ours:
                kept.append(line.strip())
        return " ".join(kept)

    def _list_apps(self, stop: threading.Event) -> str:
        _, out = self._adb(stop, "shell", _APPS)
        names = sorted({x.strip().split("/")[0] for x in out.splitlines() if "/" in x})
        return "Apps on the phone:\n" + "\n".join(names)

    def _show(self, stop: threading.Event, raw: bool = False) -> str:
        package, found = self._screen(stop)
        self.refs, self.items, self.place = {}, {}, self._place(package, found)
        alike = Counter(x.key for x in found if isinstance(x, Item))
        seen: Counter = Counter()
        lines, parts = [f"Phone, app {package}:"], []
        for x in found:
            if isinstance(x, str):
                parts.append({"text": x})
                lines.append(f"  {_shown(x, 300)}")
                continue
            ref = f"p{len(self.refs) + 1}"
            nth, of = seen[x.key], alike[x.key]
            self.refs[ref] = (x.key, nth, of, around(found, x.key, nth) if of > 1 else [])
            self.items[ref] = x
            seen[x.key] += 1
            _, role, label, place = x.key
            parts.append(
                {
                    "ref": ref,
                    "text": label,
                    "id": place,
                    "value": "(password)" if x.password else x.value,
                    "right": x.box[2],
                }
            )
            name = _shown(label, 1000) or f"({place or 'no name'})"
            value = "(password)" if x.password else _shown(x.value, 1000)
            lines.append(
                f"{ref} {role} '{name}'"
                + (f" = '{value}'" if value else "")
                + (f" [{x.chosen}]" if x.chosen else "")
            )
        if raw:
            return json.dumps(parts)
        if len(lines) == 1:
            lines.append("  (nothing on it can be read as text)")
        return cap("\n".join(lines), MAX_SCREEN)

    # ---- doing -------------------------------------------------------------------------------------------

    def _known(self, args: dict, need: str) -> tuple[str, Item]:
        ref = args.get("element")
        item = self.items.get(ref) if isinstance(ref, str) else None
        if item is None:
            raise Refused("unidentifiable", "I don't know that one. Read the phone's screen again.")
        if need not in item.can:
            raise Refused("unidentifiable", f"I can't {need} that one.")
        return ref, item

    def _again(self, ref_key: tuple, stop: threading.Event) -> Item:
        """The same thing on the screen as it is now: it may have scrolled, or the app may have gone."""
        key, nth, of, near = ref_key
        package, found = self._screen(stop)
        matches = [x for x in found if isinstance(x, Item) and x.key == key]
        if not matches and of == 1 and key[3] and _COUNTS.search(key[2]):  # "Skip in 5" is "Skip in 4" by now
            like = (*key[:2], _still(key[2]), key[3])
            matches = [
                x for x in found if isinstance(x, Item) and (*x.key[:2], _still(x.key[2]), x.key[3]) == like
            ]
        if len(matches) != of or (of > 1 and around(found, key, nth) != near):
            raise Refused("unidentifiable", "The phone's screen has changed. Read it again.")
        # it was judged by the page it was on when it was read
        if (
            rules.classify("act.phone", name=matches[nth].judged, place=self._place(package, found))
            != "change"
        ):
            raise Refused("spend", "That page is for paying, so that button is yours to press.")
        if stop.is_set():
            raise Refused("halted", "I stopped.")
        return matches[nth]

    def act(self, args: dict) -> dict:
        """What to do: summary, identity, run, and for the class the name and the place."""
        op = args.get("op")
        method = getattr(self, f"_{op}", None) if op in OPS else None
        if method is None:
            raise Refused("unidentifiable", f"On the phone I can {', '.join(OPS)}.")
        return method(args)

    def _on(self, args: dict, need: str, verb: str, do: Callable[[Item, threading.Event], str]) -> dict:
        ref, item = self._known(args, need)
        ref_key = self.refs[ref]
        label = _shown(item.key[2], 120) or item.key[3].replace("_", " ") or item.key[1]
        return {
            "summary": f"{verb} '{label}' on your phone",
            "identity": {"item": [*item.key, *ref_key[1:3]]},
            "run": lambda stop: do(self._again(ref_key, stop), stop),
            "name": item.judged,
            "place": self.place,
        }

    def _do(self, stop: threading.Event, command: str, done: str) -> str:
        code, out = self._adb(stop, "shell", command)
        if code or re.search(r"^(?:Error|Exception|java\.)", out, re.M):
            raise Refused("failed", "The phone wouldn't do that.")
        return done

    def _tap(self, args: dict) -> dict:
        return self._on(
            args, "tap", "tap", lambda x, stop: self._do(stop, f"input tap {x.middle}", "Tapped it.")
        )

    def _hold(self, args: dict) -> dict:
        def hold(x: Item, stop: threading.Event) -> str:
            return self._do(stop, f"input swipe {x.middle} {x.middle} 800", "Held it.")

        return self._on(args, "hold", "hold", hold)

    def _type(self, args: dict) -> dict:
        text = args.get("text")
        if not isinstance(text, str) or len(text) > MAX_TYPED:
            raise Refused("unidentifiable", "That needs 'text', of at most 1000 characters.")
        text = rules.typeable(text)
        if not text.isascii() or not text.isprintable():
            raise Refused(
                "unidentifiable", "On the phone I can only type plain letters, no emoji or accents."
            )

        def put(x: Item, stop: threading.Event) -> str:
            # the field's hint can stand where its text does: rubbing out what is not there does no harm
            if len(x.value) > MAX_TYPED:
                raise Refused("unidentifiable", "There is too much text in there for me to replace.")
            rub = " ".join(["67"] * len(x.value))
            parts = [f"input tap {x.middle}", "sleep 0.6"]
            if rub:
                # both ways from the end of the line: a message can have more lines
                parts += [
                    "input keyevent 123",
                    f"input keyevent {rub}",
                    f"input keyevent {rub.replace('67', '112')}",
                ]
            # "%s" is a space to `input`, so a "%s" that was asked for is typed in two goes
            for piece in re.split(r"(?<=%)(?=s)", text) if text else []:
                parts.append(f"input text {shlex.quote(piece.replace(' ', '%s'))}")
            return self._do(stop, " && ".join(parts), "Typed it.")

        return self._on(args, "type", "type into", put)

    def _press(self, args: dict) -> dict:
        key = str(args.get("key")).lower().replace("_", " ")
        if key not in KEYS:
            raise Refused("unidentifiable", f"The phone's keys are {', '.join(KEYS)}.")

        def run(stop: threading.Event) -> str:
            if key == "enter":  # it can press the button in focus
                package, found = self._screen(stop)
                name = next((x.judged for x in found if isinstance(x, Item) and x.focused), "")
                if rules.classify("act.phone", name=name, place=self._place(package, found)) != "change":
                    raise Refused("spend", "That page is for paying, so that button is yours to press.")
            return self._do(stop, f"input keyevent {KEYS[key]}", f"Pressed {key}.")

        return {"summary": f"press {key} on your phone", "identity": {"key": key}, "run": run}

    def _scroll(self, args: dict) -> dict:
        way = args.get("direction", "down")
        if way not in SCROLLS:
            raise Refused("unidentifiable", "I can scroll down, up, left or right.")

        def run(stop: threading.Event) -> str:
            # not a read of the screen: that fails on one that moves, such as a video to scroll past
            _, out = self._adb(stop, "shell", _WAKE + "dumpsys window | grep -E 'cur=|mCurrentFocus='")
            size = re.search(r"\bcur=(\d+)x(\d+)", out)
            if size is None:
                raise Refused("unidentifiable", "I couldn't tell how big the phone's screen is.")
            if rules.phone_vault(out):
                raise Refused("refused", "I'm not touching that: that's a password manager.")
            w, h = int(size[1]), int(size[2])
            a, b, c, d = SCROLLS[way]
            return self._do(
                stop,
                f"input swipe {int(a * w)} {int(b * h)} {int(c * w)} {int(d * h)} 300",
                f"Scrolled {way}.",
            )

        return {"summary": f"scroll {way} on your phone", "identity": {"way": way}, "run": run}

    def _open(self, args: dict) -> dict:
        target = str(args.get("target") or "").strip()
        app = bool(_PACKAGE.fullmatch(target))
        if not app and not _ADDRESS.fullmatch(target):
            raise Refused(
                "unidentifiable", "I need the app's package name, from the list of apps, or an address."
            )
        if app and rules.phone_vault(target):
            raise Refused("refused", "I'm not opening that: that's a password manager.")

        def run(stop: threading.Event) -> str:
            command = f"am start -a android.intent.action.VIEW -d {shlex.quote(target)}"
            if app:
                _, out = self._adb(stop, "shell", _APPS)
                start = next(
                    (x.strip() for x in out.splitlines() if x.strip().startswith(f"{target}/")), None
                )
                if start is None:
                    raise Refused("unidentifiable", f"There is no app {target} on the phone.")
                command = f"am start -n {shlex.quote(start)}"
            return self._do(stop, _WAKE + command, f"Opened {target}.")

        return {
            "summary": f"open {target.split('?')[0]} on your phone",
            "identity": {"opens": target},
            "run": run,
        }

    def _shell(self, args: dict) -> dict:
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            raise Refused("unidentifiable", "That needs 'command' as text.")
        if _RESETS.search(command):
            raise Refused("refused", "I won't wipe the phone.")
        if _DELETES.search(re.sub(r"[\"'\\\\]", "", command)) and not plain_delete(command):
            raise Refused(
                "unidentifiable",
                "To delete on the phone, use one plain rm command with the full path of each named file or "
                "folder, and nothing else in it. Never all of the storage.",
            )
        if rules.phone_vault(command):
            raise Refused("refused", "I'm not touching that: that's a password manager.")
        if _BLIND.search(command):
            raise Refused("unidentifiable", "Use tap, type, press and scroll for the screen, not a command.")

        def run(stop: threading.Event) -> str:
            code, out = self._adb(stop, "shell", command, seconds=60)
            return cap(f"phone command ended with code {code}.\n{out}")

        return {"summary": "run a command on your phone", "identity": {"command": command}, "run": run}

    def _get(self, args: dict) -> dict:
        source = self._path(args.get("path"))
        to = full_path(args.get("to"))
        if to.is_dir():
            to = to / re.sub(r'[<>:"/\\|?*]', "_", source.rsplit("/", 1)[-1])

        def pull(new: Path, stop: threading.Event) -> None:
            code, _ = self._adb(stop, "pull", source, str(new), seconds=60)
            if code:
                raise Refused("failed", "I couldn't copy that from the phone.")

        def run(stop: threading.Event) -> str:
            self.put(to, lambda new: pull(new, stop), _discard, stop)
            return f"Copied it from the phone to {to}."

        summary = f"copy {to.name} from your phone"
        return {"summary": summary, "identity": {"path": source, "to": str(to)}, "run": run}

    def _put(self, args: dict) -> dict:
        source, to = full_path(args.get("path")), self._path(args.get("to") or "/sdcard/Download/")
        if not source.is_file():
            raise Refused("unidentifiable", f"There is no file {source.name} there.")
        if to.endswith("/"):
            to += source.name

        def run(stop: threading.Event) -> str:
            code, _ = self._adb(stop, "shell", f"test -e {shlex.quote(to)}")
            if not code:
                raise Refused("unidentifiable", f"The phone already has {to}. Pick another name.")
            code, _ = self._adb(stop, "push", str(source), to, seconds=60)
            if code:
                raise Refused("failed", "I couldn't copy that to the phone.")
            return f"Copied {source.name} to {to} on the phone."

        summary = f"copy {source.name} to your phone"
        return {"summary": summary, "identity": {"path": str(source), "to": to}, "run": run}

    @staticmethod
    def _path(said: object) -> str:
        if not isinstance(said, str) or not said.startswith("/") or ".." in said.split("/"):
            raise Refused(
                "unidentifiable", "I need the full path on the phone, such as /sdcard/Download/x.jpg."
            )
        if rules.phone_vault(said):
            raise Refused("refused", "I'm not touching that: that's a password manager.")
        return said


OPS = ("tap", "hold", "type", "press", "scroll", "open", "shell", "get", "put")
