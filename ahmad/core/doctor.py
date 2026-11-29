"""`ahmad doctor`: check every component and say what is broken."""

from __future__ import annotations

import os
import shutil
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

OLLAMA_URL = os.environ.get("AHMAD_OLLAMA_URL", "http://127.0.0.1:11434")
SEARXNG_URL = os.environ.get("AHMAD_SEARXNG_URL", "http://127.0.0.1:8888")
ENV_FILE = Path(os.environ.get("AHMAD_ENV_FILE", Path.home() / ".ahmad" / "ahmad.env"))
IPC_DIR = Path(os.environ.get("AHMAD_IPC_DIR", "/run/ahmad"))
ROOT_SETUP = "sudo /usr/local/sbin/ahmad-root-setup.sh"


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fix: str = ""


def _python() -> Check:
    v = sys.version_info
    ok = (v.major, v.minor) == (3, 12)
    return Check("python", ok, f"{v.major}.{v.minor}.{v.micro}", "" if ok else "run inside the uv 3.12 venv")


def _http(name: str, url: str, path: str, fix: str) -> Check:
    try:
        r = httpx.get(url + path, timeout=3)
        return Check(name, r.is_success, f"{url} -> HTTP {r.status_code}", "" if r.is_success else fix)
    except httpx.HTTPError as e:
        return Check(name, False, f"{url} unreachable ({type(e).__name__})", fix)


def _ollama() -> Check:
    return _http("ollama", OLLAMA_URL, "/api/version", f"{ROOT_SETUP} ollama")


def _searxng() -> Check:
    return _http("searxng", SEARXNG_URL, "/healthz", f"{ROOT_SETUP} docker")


def _claude() -> Check:
    path = shutil.which("claude")
    return Check(
        "claude-cli",
        path is not None,
        path or "not on PATH",
        "" if path else "install Claude Code for this user, then run `claude` once to sign in",
    )


def _env_file() -> Check:
    if not ENV_FILE.exists():
        fix = f"put keys in ~/.config/ahmad-staging/ahmad.env, then: {ROOT_SETUP} import-env"
        return Check("secrets", False, f"{ENV_FILE} missing", fix)
    if not (ENV_FILE.is_file() and os.access(ENV_FILE, os.R_OK)):
        fix = f"make it a regular file, then chmod 600 {ENV_FILE}"
        return Check("secrets", False, f"{ENV_FILE} is not a readable file", fix)
    mode = stat.S_IMODE(ENV_FILE.stat().st_mode)
    ok = mode & 0o077 == 0
    return Check("secrets", ok, f"{ENV_FILE} mode {oct(mode)}", "" if ok else f"chmod 600 {ENV_FILE}")


def _ipc() -> Check:
    # making a socket in it needs both write and search (x) permission
    ok = IPC_DIR.is_dir() and os.access(IPC_DIR, os.W_OK | os.X_OK)
    return Check("ipc", ok, str(IPC_DIR), "" if ok else f"{ROOT_SETUP} user")


CHECKS: list[Callable[[], Check]] = [_python, _env_file, _claude, _ollama, _searxng, _ipc]


def run_checks() -> list[Check]:
    results = []
    for fn in CHECKS:
        try:
            results.append(fn())
        except Exception as e:  # a broken check must never hide the others
            results.append(Check(fn.__name__.strip("_"), False, f"check crashed: {e!r}"))
    return results
