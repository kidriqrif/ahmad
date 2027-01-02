"""Reads Claude Code session transcripts (.jsonl) for the agent coach (spec/SPEC-agents.md).

Two ways it is used:
1. As the owner (non-elevated), `ops\\ahmad-setup.ps1 chats` runs `python -m ahmad.core.chats` to export the
   newest sessions from `%USERPROFILE%\\.claude\\projects` into `ahmad_work\\agents\\agent-coach\\chats\\`
   as `claude-chats.md`. The `ahmad` service account stays shut out of the owner's profile.
2. Inside Ahmad, when the owner drops or sends a `.jsonl` chat file for the agent coach, `read_jsonl` extracts
   the same plain conversation turns.

Tool outputs, thinking blocks, system notices and `isMeta` lines are left out, and every extracted line passes
through `hide_keys` so keys never reach Claude. Only counts are printed by the CLI, never chat text.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from ahmad.brains import hide_keys

MAX_CHATS = 100_000  # characters across the synced export (newest sessions first)
MAX_FILE_BYTES = 25 * 1024 * 1024  # refuse single files larger than 25 MB
MAX_TURN_CHARS = 1_500  # cap any single message so one paste doesn't crowd out the rest
MAX_SESSIONS = 20
EXPORT_NAME = "claude-chats.md"

_NOISE = re.compile(
    r"<(?:system-reminder|local-command-[\w-]+|command-(?:name|message|args)|task-notification)\b[^>]*>.*?"
    r"</(?:system-reminder|local-command-[\w-]+|command-(?:name|message|args)|task-notification)>",
    re.I | re.S,
)
_SLIM_SPACE = re.compile(r"\n{3,}")


def default_claude_dir() -> Path:
    return Path.home() / ".claude" / "projects"


def default_dest() -> Path:
    work = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Ahmad" / "work"
    return work / "agents" / "agent-coach" / "chats" / EXPORT_NAME


def _extract_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def _clean(text: str) -> str:
    text = _NOISE.sub("", text)
    text = _SLIM_SPACE.sub("\n\n", text).strip()
    if not text:
        return ""
    if len(text) > MAX_TURN_CHARS:
        text = text[:MAX_TURN_CHARS].rstrip() + " ..."
    return hide_keys(text)


def _format_ts(raw: object) -> str:
    if not isinstance(raw, str) or not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone()
        return f"{dt:%Y-%m-%d %H:%M}"
    except ValueError:
        return ""


def parse_session(text: str, *, title: str = "") -> str:
    """Extract readable Owner / Claude turns from one Claude Code JSONL transcript."""
    turns: list[str] = []
    custom_title = ""
    first_ts = ""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        kind = obj.get("type")
        if kind == "custom-title" and isinstance(obj.get("title"), str):
            custom_title = _clean(obj["title"])[:120]
            continue
        if kind not in ("user", "assistant") or obj.get("isMeta") is True:
            continue
        msg = obj.get("message")
        if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant"):
            continue
        body = _clean(_extract_text(msg.get("content")))
        if not body:
            continue
        ts = _format_ts(obj.get("timestamp"))
        if ts and not first_ts:
            first_ts = ts
        who = "Owner" if msg["role"] == "user" else "Claude"
        head = f"**{who}** ({ts}):" if ts else f"**{who}:**"
        turns.append(f"{head}\n{body}")
    if not turns:
        return ""
    heading = custom_title or _clean(title) or "Claude Code session"
    if first_ts:
        heading = f"{heading} ({first_ts})"
    return f"### {heading}\n\n" + "\n\n".join(turns)


def read_jsonl(path: Path) -> str:
    """Read one JSONL file up to MAX_FILE_BYTES and return extracted turns (or empty string)."""
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("the chat file is too large (over 25 MB)")
    raw = path.read_text("utf-8", errors="replace")
    return parse_session(raw, title=path.stem)


def export_projects(
    projects_dir: Path,
    dest: Path,
    *,
    max_chars: int = MAX_CHATS,
    max_sessions: int = MAX_SESSIONS,
) -> tuple[int, int]:
    """Export the newest Claude Code sessions under `projects_dir` into `dest`.

    Returns (sessions_written, chars_written). Never prints chat text.
    """
    if not projects_dir.is_dir():
        return 0, 0
    files = sorted(
        (p for p in projects_dir.glob("*/*.jsonl") if p.is_file() and p.stat().st_size <= MAX_FILE_BYTES),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    sections: list[str] = []
    used = 0
    for p in files:
        if len(sections) >= max_sessions:
            break
        try:
            section = parse_session(p.read_text("utf-8", errors="replace"), title=p.parent.name)
        except OSError:
            continue
        if not section:
            continue
        need = len(section) + 2
        if used + need > max_chars:
            if not sections:
                sections.append(section[:max_chars].rstrip())
                used = len(sections[0])
            break
        sections.append(section)
        used += need
    if not sections:
        return 0, 0
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    body = (
        f"# Synced Claude Code chats ({stamp}, {len(sections)} sessions)\n\n" + "\n\n".join(sections) + "\n"
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, dest)
    return len(sections), len(body)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    src = Path(args[0]) if len(args) >= 1 else default_claude_dir()
    dst = Path(args[1]) if len(args) >= 2 else default_dest()
    count, chars = export_projects(src, dst)
    print(f"[ahmad] synced {count} Claude Code session(s) ({chars} chars) to {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
