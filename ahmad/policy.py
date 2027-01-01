"""The autonomy policy and the gate. Levels are decided here, in code, never by a model.

Level 1: just do it. Level 2: do it, then say so. Level 3: ask the owner first.
The gate is the only thing that runs an action's handler, and only the handler bound to its kind.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from ahmad.core.store import audit, get_state, is_halted, is_paused, now, set_state

# "x.*" matches every kind under x. Anything not listed is Level 3.
BASE: dict[str, int] = {
    "read.*": 1,
    "organise.*": 1,
    "self.reminder": 1,
    "self.note": 1,
    "self.calendar": 1,
    "draft": 1,
    "shell.safe": 1,
    "venv.install": 1,
    "message.owner": 1,
    # the laptop, through hands (spec/SPEC-ahmad-hands.md)
    "see.*": 1,
    "act.*": 2,
    "reply.routine": 2,
    "calendar.accept": 2,
    "file.write_outside_work": 2,
    "message.contact": 3,
    "call.*": 3,
    "text.*": 3,
}
# Never below Level 3, whatever a rule, a model or the learning loop says.
FLOORED = {
    "contact.new",
    "money.*",
    "delete.irreversible",
    "system.*",
    "skill.install",
    "share.personal_data",
    "post.public",
}
# Outbound or sharing: Level 3 when the request came from untrusted text (email, web, files).
OUTBOUND = {
    "reply.routine",
    "calendar.accept",
    "message.contact",
    "call.*",
    "text.*",
    "contact.new",
    "share.personal_data",
    "post.public",
}
BULK = 200
APPROVAL_TTL = timedelta(hours=12)  # an unanswered approval expires, and nothing happens
UNDO_TTL = timedelta(hours=24)
LEARN_AFTER = 3  # approvals of one kind before Ahmad offers to stop asking

# What the owner calls a kind in "always ask me about X" / "you can just do X". First name is the spoken one.
ALIASES: dict[str, list[str]] = {
    "self.reminder": ["reminders", "reminders and timers", "timers", "setting reminders"],
    "organise.reminders": ["cancelling reminders"],
    "read.web": ["searches", "web searches", "searching", "searching the web", "search"],
    "read.weather": ["the weather", "weather"],
    "read.time": ["the time", "time"],
    "read.laptop": ["checking the laptop", "laptop details"],
    "organise.newsletter": ["newsletters"],
    "self.note": ["notes", "to dos", "todos", "my to do list", "notes and to dos"],
    "self.calendar": ["my own calendar", "my calendar"],
    "draft": ["drafts", "email drafts"],
    "read.email": ["reading my email", "my email", "my emails"],
    "read.news": ["the news", "headlines", "the headlines"],
    "read.calendar": ["reading my calendar"],
    "reply.routine": ["routine replies", "replies"],
    "calendar.accept": ["calendar invites", "invites"],
    "message.contact": ["messages", "messaging people"],
    "text.*": ["texts", "texting people"],
    "call.*": ["calls", "calling people"],
    "file.write_outside_work": ["files outside your folder"],
    "money.*": ["money", "payments", "paying", "buying things"],
    "see.*": ["reading the screen", "looking at my screen"],
    "act.*": ["controlling the laptop", "controlling my laptop", "using the laptop"],
    "act.phone": [
        "controlling the android",
        "controlling my android",
        "using the android",
        "using my android",
    ],
    "act.shell": ["running programs", "running commands"],
    "act.delete": ["deleting things", "deleting", "deleting files"],
    "delete.irreversible": ["deleting for good", "permanent deletes"],
    "system.*": ["system changes", "admin changes"],
    "contact.new": ["new contacts"],
    "skill.install": ["new skills", "installing skills"],
    "share.personal_data": ["sharing my data", "my personal data"],
    "post.public": ["posting", "posting online"],
}
_BY_ALIAS = {a: k for k, names in ALIASES.items() for a in names}

# Why an action is at Level 3, said to the owner when Ahmad asks.
WHY = {
    "malformed": "your rules file is broken",
    "paused": "autonomy's paused",
    "floored": "I always check with you on that kind of thing",
    "untrusted": "the request came from something I read, not from you",
    "rule": "your rules say to ask",
    "default": "I don't do that kind of thing on my own",
}


def _match(table, kind: str):
    if kind in table:
        return table[kind] if isinstance(table, dict) else True
    head = kind.split(".", 1)[0] + ".*"
    if head in table:
        return table[head] if isinstance(table, dict) else True
    return None


@dataclass
class Action:
    kind: str
    target: str = ""
    details: dict = field(default_factory=dict)
    count: int = 1
    provenance: str = "owner"  # "owner" or "untrusted"
    summary: str = ""  # what it does, as Ahmad says it: "remind you to stretch at 3 p.m."
    urgent: bool = False  # if it needs the owner's okay, alert their phone instead of waiting for the laptop

    @property
    def logged(self) -> str:
        """The target as the audit log may keep it. Nothing is ever erased there, so no search words."""
        if self.kind == "act.open":  # a search page has them after the "?" or "#"
            address, query, _ = self.target.partition(
                "?"
            )  # no file name has a "?" or a "/", but one may have a "#"
            return address.partition("#")[0] if query or "/" in address else address
        return "" if self.kind == "read.web" else self.target


def _urgent(a: Action) -> bool:
    """The owner's rule (spec, "when an approval is urgent"): the request came from the owner, and a due time
    the owner's own words gave (a reminder or timer) falls before the approval expires. Code decides; a flag a
    caller sets on something Ahmad read never counts."""
    if a.provenance != "owner":
        return False
    due = a.details.get("due")
    if a.kind == "self.reminder" and isinstance(due, datetime):
        now_ = datetime.now(due.tzinfo)
        return now_ < due <= now_ + APPROVAL_TTL
    return a.urgent


def _dump(a: Action) -> str:
    return json.dumps(asdict(a), default=lambda o: {"__dt": o.isoformat()})


def _load(text: str) -> Action:
    hook = lambda d: datetime.fromisoformat(d["__dt"]) if set(d) == {"__dt"} else d  # noqa: E731
    return Action(**json.loads(text, object_hook=hook))


def kind_for(said: str) -> str | None:
    """'the newsletters' -> 'organise.newsletter'; None if Ahmad doesn't know what it covers."""
    said = said.strip()
    for x in (said, said.removeprefix("the ").removeprefix("my ")):
        if x in _BY_ALIAS:
            return _BY_ALIAS[x]
    return None


def name_of(kind: str) -> str:
    return ALIASES.get(kind, [kind])[0]


def is_floored(kind: str) -> bool:
    return bool(_match(FLOORED, kind))


def allowed_level(kind: str) -> int:
    """What "you can just do X" sets: Level 1 if X is already Level 1, else Level 2 (do it, then say so)."""
    return min(_match(BASE, kind) or 3, 2)


def level(
    action: Action, *, suggested: int | None = None, rules: dict[str, int] | None = None, paused: bool = False
) -> int:
    """`rules=None` means autonomy.yaml is malformed: everything is Level 3 until it's fixed."""
    if rules is None or paused:
        return 3
    k, d = action.kind, action.details
    if _match(FLOORED, k):
        return 3
    lvl = _match(BASE, k) or 3
    rule = _match(rules, k)
    if rule is not None:
        lvl = rule  # owner rules may lower an unfloored kind
    # after the rule: no rule skips these checks
    if k == "reply.routine" and not (d.get("approved_contact") and d.get("approved_template")):
        lvl = 3
    if k == "calendar.accept" and not (d.get("trusted_sender") and d.get("owner_free")):
        lvl = 3
    lvl = max(lvl, suggested or 1)  # a model can only raise
    if lvl == 1 and action.count > BULK:
        lvl = 2
    if action.provenance != "owner" and _match(OUTBOUND, k):
        lvl = 3
    return lvl


class _StrictLoader(yaml.SafeLoader):
    """A key given twice is ambiguous (`level: 3` then `level: 1`), so the file counts as malformed."""

    def construct_mapping(self, node, deep=False):
        merge = "tag:yaml.org,2002:merge"  # `<<: *base` is YAML's own override, not a key given twice
        keys = [self.construct_object(k, deep=True) for k, _ in node.value if k.tag != merge]
        if len(keys) != len(set(keys)):
            raise yaml.constructor.ConstructorError(None, None, "duplicate key", node.start_mark)
        return super().construct_mapping(node, deep)


def _read(path: Path):
    return yaml.load(path.read_text(encoding="utf-8-sig"), _StrictLoader)  # noqa: S506 (a SafeLoader)


def load_rules(path: Path) -> dict[str, int] | None:
    """Missing file: no rules. Malformed file: None, which makes every action Level 3."""
    if not path.exists():
        return {}
    try:
        data = _read(path)
        if data is None:  # an empty file
            return {}
        if not isinstance(data, dict):
            return None
        out = {}
        for r in data.get("rules", []):
            kind, lvl = r["kind"], r["level"]
            # exactly 1, 2 or 3: no "1", 1.5 or true coerced into a level
            if not isinstance(kind, str) or type(lvl) is not int or lvl not in (1, 2, 3) or kind in out:
                return None
            out[kind] = lvl
        return out
    except (OSError, yaml.YAMLError, AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return None


def save_rule(path: Path, kind: str, lvl: int, said: str) -> bool:
    """Set the owner's rule for one kind. False, and nothing written, if the file is malformed."""
    if load_rules(path) is None:
        return False  # never overwrite a file the owner has to fix by hand
    # shortcut: rewriting drops YAML comments and anchors; fine while the owner edits rules by voice
    data = (_read(path) if path.exists() else None) or {}
    rules = [r for r in data.get("rules", []) if r["kind"] != kind]
    if lvl == 3 and kind.endswith(".*"):  # "always ask" also takes back an earlier "just do" for one of them
        rules = [r for r in rules if not (r["kind"].startswith(kind[:-1]) and r["level"] < 3)]
    data["rules"] = [*rules, {"said": said, "kind": kind, "level": lvl}]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    os.replace(tmp, path)  # atomic: a crash leaves the old file or the new one, never half of one
    return True


def journal(conn: sqlite3.Connection, inverse: Action) -> None:
    """Remember how to reverse what just ran, for "undo that" within UNDO_TTL. The gate runs the inverse."""
    conn.execute(
        "INSERT INTO undo(inverse, created, expires) VALUES (?,?,?)", (_dump(inverse), now(), now(UNDO_TTL))
    )


Handler = Callable[[Action], Awaitable[str]]


class Failed(Exception):
    """A handler couldn't do it. Its message is said as is, and the action doesn't count as done."""


@dataclass
class Outcome:
    status: str  # ran | needs_approval | halted | unavailable | gone | failed
    text: str
    level: int | None = None
    approval: int | None = None  # the queued approval's id, when status is needs_approval


class Gate:
    def __init__(self, conn: sqlite3.Connection, rules_path: Path):
        self.conn = conn
        self.rules_path = rules_path
        self.handlers: dict[str, Handler] = {}

    def register(self, kind: str, handler: Handler) -> None:
        assert "*" not in kind and kind not in self.handlers, kind
        self.handlers[kind] = handler

    async def run(self, action: Action, *, suggested: int | None = None, actor: str = "core") -> Outcome:
        if is_halted(self.conn):
            audit(self.conn, actor, action.kind, "refused_halt", target=action.logged)
            return Outcome("halted", "I'm stopped right now. Say carry on when you want me back.")
        rules, paused = load_rules(self.rules_path), is_paused(self.conn)
        lvl = level(action, suggested=suggested, rules=rules, paused=paused)
        handler = self.handlers.get(action.kind)
        if handler is None:
            audit(self.conn, actor, action.kind, "unavailable", lvl, target=action.logged)
            return Outcome("unavailable", "I can't do that yet.", lvl)
        if lvl == 3:
            reason = _reason(action, rules, paused)
            expires, due = now(APPROVAL_TTL), action.details.get("due")
            if action.kind == "self.reminder" and isinstance(due, datetime):  # a yes after that sets nothing
                expires = min(expires, due.astimezone(UTC).isoformat(timespec="seconds"))
                if expires <= now():  # a text that waited too long
                    audit(self.conn, actor, action.kind, "failed", lvl, target=action.logged)
                    return Outcome("failed", "That time has already passed, so I haven't set it.", lvl)
            cur = self.conn.execute(
                "INSERT INTO approvals(kind, action, reason, created, expires, urgent) VALUES (?,?,?,?,?,?)",
                (action.kind, _dump(action), reason, now(), expires, int(_urgent(action))),
            )
            n = cur.lastrowid
            audit(self.conn, actor, action.kind, "needs_approval", lvl, target=action.logged, approval=n)
            return Outcome("needs_approval", self.ask(n), lvl, n)
        try:
            text = await handler(action)
        except Failed as e:
            audit(self.conn, actor, action.kind, "failed", lvl, target=action.logged)
            return Outcome("failed", str(e), lvl)
        except BaseException:  # a halt, or hands went away: it may have been done
            audit(self.conn, actor, action.kind, "cut off", lvl, target=action.logged)
            raise
        audit(self.conn, actor, action.kind, "ran", lvl, target=action.logged)
        return Outcome("ran", text, lvl)

    def ask(self, approval: int, call: bool = False) -> str:
        """The question for one approval. `call` words it for a phone call, where the owner just answers."""
        row = self.conn.execute("SELECT * FROM approvals WHERE id=?", (approval,)).fetchone()
        a = _load(row["action"])
        if call:
            return (
                f"I want to {a.summary or 'do something new'}. I'm asking because {WHY[row['reason']]}. "
                "If you leave it, nothing happens. What do you say?"
            )
        return (
            f"I need your okay to {a.summary or 'do something new'}, because {WHY[row['reason']]}. "
            "If you leave it, nothing happens. Press the key and say yes, or just say no."
        )

    def waiting(self) -> list[int]:
        """Approvals still open, oldest first. Expires the stale ones on the way."""
        for r in self.conn.execute(
            "SELECT id, kind FROM approvals WHERE decided IS NULL AND expires <= ?", (now(),)
        ).fetchall():
            self._close(r["id"], "expired")
            audit(self.conn, "core", r["kind"], "expired", 3, approval=r["id"])
        rows = self.conn.execute("SELECT id FROM approvals WHERE decided IS NULL ORDER BY id").fetchall()
        return [r["id"] for r in rows]

    async def approve(self, approval: int) -> Outcome:
        """The owner said yes (a verified speaker, or on a call to the question just read out: the caller
        checks). Runs the action exactly once."""
        if approval not in self.waiting():
            return Outcome("gone", "That one's gone already, so I haven't done anything.")
        row = self.conn.execute("SELECT * FROM approvals WHERE id=?", (approval,)).fetchone()
        if is_halted(self.conn):
            audit(self.conn, "owner", row["kind"], "refused_halt", 3, approval=approval)
            return Outcome("halted", "I'm stopped right now. Say carry on when you want me back.")
        action = _load(row["action"])
        handler = self.handlers.get(action.kind)
        if handler is None:  # the skill went away while this waited
            self._close(approval, "unavailable")
            audit(self.conn, "owner", action.kind, "unavailable", 3, approval=approval)
            return Outcome("unavailable", "I can't do that any more, so I've dropped it.", 3)
        self._close(approval, "approved")  # before running, so a second yes can never run it twice
        try:
            text = await handler(action)
        except Failed as e:  # closed as failed, so it never counts toward a learning offer
            self._close(approval, "failed")
            audit(self.conn, "owner", action.kind, "failed", 3, target=action.logged, approval=approval)
            return Outcome("failed", str(e), 3)
        except asyncio.CancelledError:  # a halt (or a shutdown) stopped it mid-run: never counts as approved
            self._close(approval, "cancelled")
            audit(self.conn, "owner", action.kind, "cancelled", 3, target=action.logged, approval=approval)
            raise
        except Exception:
            self._close(approval, "failed")
            audit(self.conn, "owner", action.kind, "cut off", 3, target=action.logged, approval=approval)
            raise
        audit(self.conn, "owner", action.kind, "approved", 3, target=action.logged, approval=approval)
        return Outcome("ran", text, 3)

    def reject(self, approval: int) -> Outcome:
        if approval not in self.waiting():
            return Outcome("gone", "That one's gone already.")
        row = self.conn.execute("SELECT kind FROM approvals WHERE id=?", (approval,)).fetchone()
        self._close(approval, "rejected")
        audit(self.conn, "owner", row["kind"], "rejected", 3, approval=approval)
        return Outcome("ran", "Okay, I won't.")

    def replace(self, kind: str, target: str) -> None:
        """Drop what still waits of this kind and target: something newer takes its place."""
        for n in self.waiting():
            row = self.conn.execute("SELECT kind, action FROM approvals WHERE id=?", (n,)).fetchone()
            if row["kind"] == kind and _load(row["action"]).target == target:
                self.drop(n)

    def drop(self, approval: int) -> None:
        """Close this one, if it is still open: nothing waits for the answer any more."""
        if approval in self.waiting():
            action = self.action_of(approval)
            self._close(approval, "replaced")
            audit(self.conn, "core", action.kind, "replaced", 3, target=action.target, approval=approval)

    def _close(self, approval: int, decision: str) -> None:
        self.conn.execute(
            "UPDATE approvals SET decided=?, decision=? WHERE id=?", (now(), decision, approval)
        )

    def kind_of(self, approval: int) -> str:
        return self.conn.execute("SELECT kind FROM approvals WHERE id=?", (approval,)).fetchone()["kind"]

    def action_of(self, approval: int) -> Action:
        row = self.conn.execute("SELECT action FROM approvals WHERE id=?", (approval,)).fetchone()
        return _load(row["action"])

    def offer_due(self, kind: str) -> bool:
        """True once the owner has said yes LEARN_AFTER times to a kind they could hand over.
        Only default asks count: not ones the owner's own rule asked for, a pause, or untrusted text. And
        only kinds that are Level 3 at base: a Level 1 kind that a model raised has no rule to lower."""
        if is_floored(kind) or (_match(BASE, kind) or 3) < 3:
            return False
        n = self.conn.execute(
            "SELECT count(*) FROM approvals WHERE kind=? AND decision='approved' AND reason='default'"
            " AND decided > ?",
            (kind, get_state(self.conn, f"offered:{kind}")),
        ).fetchone()[0]
        return n >= LEARN_AFTER

    def offered(self, kind: str) -> None:
        set_state(self.conn, f"offered:{kind}", now())  # counting starts again from here

    async def undo(self, may: Callable[[Action], bool] = lambda a: True) -> Outcome:
        """Reverse the last thing, if `may` allows that."""
        row = self.conn.execute(
            "SELECT * FROM undo WHERE undone IS NULL AND expires > ? ORDER BY id DESC LIMIT 1", (now(),)
        ).fetchone()
        if row is None:
            return Outcome("gone", "There's nothing I can undo.")
        inverse = _load(row["inverse"])
        if not may(inverse):
            audit(self.conn, "owner", inverse.kind, "refused_unverified", target=inverse.target)
            return Outcome("unverified", "")
        out = await self.run(inverse, actor="owner")
        if out.status in ("ran", "needs_approval"):  # a queued inverse is answered through the approval
            self.conn.execute("UPDATE undo SET undone=? WHERE id=?", (now(), row["id"]))
        return out


def _reason(action: Action, rules: dict[str, int] | None, paused: bool) -> str:
    """Which of level()'s Level 3 paths this action took, so Ahmad can say why it's asking."""
    if rules is None:
        return "malformed"
    if paused:
        return "paused"
    if is_floored(action.kind):
        return "floored"
    if action.provenance != "owner" and _match(OUTBOUND, action.kind):
        return "untrusted"
    if _match(rules, action.kind) == 3:
        return "rule"
    return "default"
