"""`ahmad doctor`: check every component and say what is broken."""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from ahmad import brains
from ahmad.core import notify, win32
from ahmad.core.config import Settings
from ahmad.core.importenv import env_path

ENV_FILE = env_path()
# in full: the default execution policy refuses a bare script path
SETUP = "powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\\ahmad-setup.ps1"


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
    url = Settings().ahmad_ollama_url
    if urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1"):  # private requests are sent here
        fix = "set AHMAD_OLLAMA_URL back to http://127.0.0.1:11434"
        return Check("ollama", False, f"{url} is not on this laptop, so private requests would leave it", fix)
    return _http("ollama", url, "/api/version", f"{SETUP} ollama")


def _searxng() -> Check:
    return _http("searxng", Settings().ahmad_searxng_url, "/healthz", f"{SETUP} search")


def _claude() -> Check:
    path = brains.find_claude()
    return Check(
        "claude-cli",
        path is not None,
        path or "claude.exe not on PATH",
        "" if path else "install the native Claude Code for this account, then run `claude` once to sign in",
    )


def _private_fix(path: Path) -> str:
    # one run that only takes access away: /reset would first hand out whatever the folder above allows
    rights = "(OI)(CI)F" if path.is_dir() else "F"
    keep = (win32.current_sid(), win32.SYSTEM, win32.ADMINISTRATORS)
    command = f'icacls "{path}" /inheritance:r /grant:r ' + " ".join(f'"*{sid}:{rights}"' for sid in keep)
    if others := win32.others_with_access(path):  # /grant:r leaves another account's own entry in place
        command += " /remove:g " + " ".join(f'"*{sid}"' for sid in others)
    return command


def _env_file() -> Check:
    if not ENV_FILE.exists():
        fix = f"put keys in ~\\.ahmad-staging\\ahmad.env, then: {SETUP} import-env"
        return Check("secrets", False, f"{ENV_FILE} missing", fix)
    try:
        with ENV_FILE.open("rb") as f:
            f.read(1)
    except OSError:
        fix = "make it a file this account can read"
        return Check("secrets", False, f"{ENV_FILE} is not a readable file", fix)
    others = win32.others_with_access(ENV_FILE)
    detail = f"{ENV_FILE} " + (f"also open to {', '.join(others)}" if others else "is private")
    return Check("secrets", not others, detail, _private_fix(ENV_FILE) if others else "")


def _owner() -> Check:
    owner = Settings().ahmad_owner
    ok = win32.account_sid(owner) is not None
    detail = f"only {owner} may talk to core" if ok else f"AHMAD_OWNER {owner!r} is not a user here"
    return Check("owner", ok, detail, "" if ok else f"{SETUP} deploy")


def _notes() -> Check:
    d = Settings().ahmad_work / "notes"
    try:
        with tempfile.TemporaryFile(dir=d):  # notes are written as a temp file, then renamed in
            pass
    except OSError:
        return Check("notes", False, str(d), f"{SETUP} deploy")
    return Check("notes", True, str(d))


def _store() -> Check:
    from ahmad.core.store import VERSION, open_store

    path = Settings().db_path
    if path.parent.exists() and (others := win32.others_with_access(path.parent)):
        detail = f"{path.parent} also open to {', '.join(others)}"
        return Check("store", False, detail, _private_fix(path.parent))
    conn = open_store(path)
    try:
        v = conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()
    others = win32.others_with_access(path)
    ok = v == VERSION and not others
    privacy = f"also open to {', '.join(others)}" if others else "private"
    return Check("store", ok, f"{path} schema v{v}/{VERSION}, {privacy}", "" if ok else _private_fix(path))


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
        return Check("nim", False, "NVIDIA_API_KEY not set", f"add it, then: {SETUP} import-env")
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


def _ntfy() -> Check:
    # no request is sent: a check must not ring the owner's phone
    s = Settings()
    topic = notify.topic_of(s)
    if not topic:
        return Check(
            "ntfy",
            False,
            "NTFY_TOPIC not set, or not 1-64 letters, digits, - or _: no phone alerts",
            f"add a long random name, then: {SETUP} import-env",
        )
    if len(topic) < 16:
        return Check("ntfy", False, "NTFY_TOPIC is short enough to guess", "use a longer random name")
    if not s.ahmad_ntfy_url.startswith("https://"):
        return Check("ntfy", False, "AHMAD_NTFY_URL is not https, so the topic name travels in the clear", "")
    return Check("ntfy", True, "topic set, urgent approvals alert your phone")


def _model_pulled(name: str, model: str) -> Check:
    try:
        tags = httpx.get(Settings().ahmad_ollama_url + "/api/tags", timeout=3).json()
        names = [m["name"] for m in tags.get("models", [])]
    except (httpx.HTTPError, ValueError, KeyError) as e:
        return Check(name, False, f"ollama unreachable ({type(e).__name__})", f"{SETUP} ollama")
    # Ollama lists a bare name such as "llama3.1" as "llama3.1:latest"
    tagged = model if ":" in model.rsplit("/", 1)[-1] else model + ":latest"
    ok = tagged in names
    return Check(name, ok, model + (" pulled" if ok else " not pulled"), "" if ok else f"ollama pull {model}")


def _local_model() -> Check:
    return _model_pulled("local-model", Settings().ahmad_local_model)


def _label_model() -> Check:
    # a missing label model fails open on every turn: the privacy check silently never runs
    s = Settings()
    return _model_pulled("label-model", s.ahmad_label_model or s.ahmad_local_model)


CHECKS: list[Callable[[], Check]] = [
    _python,
    _env_file,
    _store,
    _rules,
    _claude,
    _nim,
    _ntfy,
    _ollama,
    _local_model,
    _label_model,
    _searxng,
    _owner,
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
