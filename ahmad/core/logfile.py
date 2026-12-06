"""Send output to a file, for the two programs that run with no console."""

from __future__ import annotations

import sys
from pathlib import Path

from ahmad.core import win32


def log_to(path: Path) -> None:
    win32.make_private_dir(path.parent)  # core's log shares a folder with the database and the secrets
    sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 (lives as long as the process)
