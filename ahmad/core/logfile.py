"""Send output to a file, for the two programs that run with no console."""

from __future__ import annotations

import sys
from pathlib import Path


def log_to(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 (lives as long as the process)
