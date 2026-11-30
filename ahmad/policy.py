"""The autonomy policy and the gate. Levels are decided here, in code, never by a model.

Level 1: just do it. Level 2: do it, then say so. Level 3: ask the owner first.
The gate is the only thing that runs an action's handler, and only the handler bound to its kind.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ahmad.core.store import audit, is_halted, is_paused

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
    if k == "reply.routine" and not (d.get("approved_contact") and d.get("approved_template")):
        lvl = 3
    if k == "calendar.accept" and not (d.get("trusted_sender") and d.get("owner_free")):
        lvl = 3
    rule = _match(rules, k)
    if rule is not None:
        lvl = rule  # owner rules may lower an unfloored kind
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


def load_rules(path: Path) -> dict[str, int] | None:
    """Missing file: no rules. Malformed file: None, which makes every action Level 3."""
    if not path.exists():
        return {}
    try:
        data = yaml.load(path.read_text(), _StrictLoader)  # noqa: S506 (a SafeLoader)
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


Handler = Callable[[Action], Awaitable[str]]


@dataclass
class Outcome:
    status: str  # ran | needs_approval | halted | unavailable
    text: str
    level: int | None = None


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
            audit(self.conn, actor, action.kind, "refused_halt", target=action.target)
            return Outcome("halted", "I'm stopped right now. Say carry on when you want me back.")
        lvl = level(
            action, suggested=suggested, rules=load_rules(self.rules_path), paused=is_paused(self.conn)
        )
        handler = self.handlers.get(action.kind)
        if handler is None:
            audit(self.conn, actor, action.kind, "unavailable", lvl, target=action.target)
            return Outcome("unavailable", "I can't do that yet.", lvl)
        if lvl == 3:
            # shortcut: no approval queue yet (Phase 2), so a Level 3 action is refused, never run
            audit(self.conn, actor, action.kind, "needs_approval", lvl, target=action.target)
            return Outcome(
                "needs_approval",
                "That needs your okay first, and I can't ask for approvals yet, so I haven't done it.",
                lvl,
            )
        text = await handler(action)
        audit(self.conn, actor, action.kind, "ran", lvl, target=action.target)
        return Outcome("ran", text, lvl)
