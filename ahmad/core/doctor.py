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

from ahmad.core.config import Settings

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
    return _http("ollama", Settings().ahmad_ollama_url, "/api/version", f"{ROOT_SETUP} ollama")


def _searxng() -> Check:
    return _http("searxng", Settings().ahmad_searxng_url, "/healthz", f"{ROOT_SETUP} docker")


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


def _notes() -> Check:
    d = Settings().ahmad_work / "notes"
    ok = d.is_dir() and os.access(d, os.W_OK | os.X_OK)  # notes are written as a temp file, then renamed in
    return Check("notes", ok, str(d), "" if ok else f"{ROOT_SETUP} user")


def _store() -> Check:
    from ahmad.core.store import VERSION, open_store

    path = Settings().db_path
    conn = open_store(path)
    try:
        v = conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()
    mode = stat.S_IMODE(path.stat().st_mode)
    ok = v == VERSION and mode == 0o600
    return Check(
        "store", ok, f"{path} schema v{v}/{VERSION} mode {oct(mode)}", "" if ok else f"chmod 600 {path}"
    )


def _rules() -> Check:
    from ahmad.policy import load_rules

    path = Settings().ahmad_home / "autonomy.yaml"
    rules = load_rules(path)
    if rules is None:
        return Check(
            "rules",
            False,
            f"{path} is malformed: every action needs approval until it's fixed",
            "fix the YAML: rules: [{said: ..., kind: ..., level: 1|2|3}]",
        )
    return Check("rules", True, f"{len(rules)} owner rule(s)" if rules else "defaults (no autonomy.yaml)")


def _nim() -> Check:

    s = Settings()
    if s.nvidia_api_key is None:
        return Check("nim", False, "NVIDIA_API_KEY not set", f"add it, then: {ROOT_SETUP} import-env")
    try:
        r = httpx.get(
            f"{s.ahmad_nim_url}/models",
            timeout=5,
            headers={"Authorization": f"Bearer {s.nvidia_api_key.get_secret_value()}"},
        )
    except httpx.HTTPError as e:
        return Check("nim", False, f"unreachable ({type(e).__name__})", "check the network")
    ok = r.is_success and s.ahmad_nim_model in r.text
    detail = f"HTTP {r.status_code}, {s.ahmad_nim_model} {'listed' if ok else 'missing'}"
    return Check("nim", ok, detail, "" if ok else "check the key, or set AHMAD_NIM_MODEL to a listed model")


def _local_model() -> Check:

    s = Settings()
    model = s.ahmad_local_model
    try:
        tags = httpx.get(s.ahmad_ollama_url + "/api/tags", timeout=3).json()
        names = [m["name"] for m in tags.get("models", [])]
    except (httpx.HTTPError, ValueError, KeyError) as e:
        return Check("local-model", False, f"ollama unreachable ({type(e).__name__})", f"{ROOT_SETUP} ollama")
    ok = model in names
    return Check(
        "local-model", ok, model + (" pulled" if ok else " not pulled"), "" if ok else f"ollama pull {model}"
    )


CHECKS: list[Callable[[], Check]] = [
    _python,
    _env_file,
    _store,
    _rules,
    _claude,
    _nim,
    _ollama,
    _local_model,
    _searxng,
    _ipc,
    _notes,
]


def run_checks() -> list[Check]:
    results = []
    for fn in CHECKS:
        try:
            results.append(fn())
        except Exception as e:  # a broken check must never hide the others
            results.append(Check(fn.__name__.strip("_"), False, f"check crashed: {e!r}"))
    return results
