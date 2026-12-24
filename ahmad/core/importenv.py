"""Merge KEY=value lines from stdin into ahmad.env. `ops\\ahmad-setup.ps1` runs this AS the core account,
so the file is written by its owner. Any line it can't parse aborts before anything is written. It never
prints values."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from ahmad.core import win32

STAGING = Path.home() / ".ahmad-staging" / "ahmad.env"  # where the logins save, for import-env to take in
LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def env_path() -> Path:
    """The one secrets file: Settings reads it, the importer writes it and doctor checks it."""
    return Path.home() / ".ahmad" / "ahmad.env"


def parse(data: bytes, where: str) -> dict[str, str]:
    """Keys with an empty value are left out. Exits, naming the line but never its text."""
    try:
        text = data.decode("utf-8-sig")  # Windows editors like to start a file with a BOM
    except UnicodeDecodeError:
        sys.exit(f"import-env: {where} is not UTF-8 text; nothing changed")
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = LINE.match(line)
        if not m or "\0" in line:
            sys.exit(f"import-env: {where} line {n} is not KEY=value; nothing changed")
        if m.group(2):
            out[m.group(1)] = m.group(2)
    return out


def already_set(path: Path, prefix: str) -> bool:
    """True, and says so, when the file has a value for any PREFIX setting: a login never replaces one."""
    old = path.read_text("utf-8-sig", errors="replace") if path.exists() else ""
    key = re.compile(rf"\s*(?:export\s+)?{prefix}\w*\s*=\s*\S", re.IGNORECASE)  # blank ones are fine
    if any(key.match(line) for line in old.splitlines()):
        print(f"{path} already has {prefix} settings; delete those lines first, nothing changed")
        return True
    return False


def append_lines(path: Path, lines: list[str]) -> None:
    """Add lines to the end of a file, on a line of their own. Nothing already there is changed."""
    if any(len(line.splitlines()) != 1 for line in lines):  # or a token could add a setting
        sys.exit("a value has a line break in it; nothing saved")
    old = path.read_text("utf-8-sig", errors="replace") if path.exists() else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(("\n" if old and not old.endswith("\n") else "") + "\n".join(lines) + "\n")


def merge(path: Path, new: dict[str, str]) -> dict[str, str]:
    cur = parse(path.read_bytes(), str(path)) if path.exists() else {}
    # Settings ignores case, so one spelling per key or an old one can win over the new value
    cur = {k.upper(): v for k, v in cur.items()} | {k.upper(): v for k, v in new.items()}
    win32.make_private_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(b"")
    win32.make_private(tmp)  # locked down before the first secret goes in; the permissions move with it
    tmp.write_text("".join(f"{k}={v}\n" for k, v in sorted(cur.items())), encoding="utf-8")
    os.replace(tmp, path)
    return cur


def main() -> None:
    data = sys.stdin.buffer.read()
    new = parse(data, "staging file")
    cur = merge(env_path(), new)
    print(f"imported {len(new)} key(s); ahmad.env now has {len(cur)}: " + ", ".join(sorted(cur)))
    lines = (LINE.match(line) for line in data.decode("utf-8-sig").splitlines())
    blank = {m.group(1).upper() for m in lines if m and not m.group(2)}
    if kept := sorted((blank & cur.keys()) - {k.upper() for k in new}):
        print("blank in the staging file, so left as they are in ahmad.env: " + ", ".join(kept))


if __name__ == "__main__":
    main()
