"""The three brains (Claude CLI, NVIDIA NIM, local Ollama) and the router that picks between them."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
from pathlib import Path

import httpx

from ahmad.core.config import Settings

Messages = list[dict[str, str]]
NAMES = {"claude": "Claude", "nim": "NIM", "local": "my local model"}


class BrainError(Exception):
    pass


def _why(e: Exception) -> str:
    """Error name plus HTTP status: what the audit log keeps of a failed request, so a 429 shows as one."""
    if isinstance(e, httpx.HTTPStatusError):
        return f"{type(e).__name__} {e.response.status_code}"
    return type(e).__name__


class TokenBucket:
    """NIM's free key allows about 40 requests a minute."""

    def __init__(self, per_minute: int = 40):
        self.rate = per_minute / 60
        self.capacity = float(per_minute)
        self.tokens = float(per_minute)
        self.updated = time.monotonic()

    def try_take(self) -> float:
        """Take a token and return 0, or return the seconds until one is free."""
        t = time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (t - self.updated) * self.rate)
        self.updated = t
        if self.tokens >= 1:
            self.tokens -= 1
            return 0.0
        return (1 - self.tokens) / self.rate


class Nim:
    name = "nim"
    timeout = 6.0  # free tier is fast but not guaranteed; past this, fall back
    max_tokens = 400
    temperature = 0.5

    def __init__(self, s: Settings, bucket: TokenBucket | None = None):
        self.s = s
        self.bucket = bucket or TokenBucket()

    async def ask(self, system: str, messages: Messages) -> str:
        if self.s.nvidia_api_key is None:
            raise BrainError("no NVIDIA key")
        if (wait := self.bucket.try_take()) > 0:
            raise BrainError(f"rate limit, next slot in {wait:.0f}s")
        body = {
            "model": self.s.ahmad_nim_model,
            "messages": [{"role": "system", "content": system}, *messages],
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            # the 3.5 models think by default and return no content with a small max_tokens
            "chat_template_kwargs": {"enable_thinking": False},
        }
        headers = {"Authorization": f"Bearer {self.s.nvidia_api_key.get_secret_value()}"}
        try:
            async with asyncio.timeout(self.timeout), httpx.AsyncClient() as c:
                for attempt in range(2):
                    r = await c.post(
                        f"{self.s.ahmad_nim_url}/chat/completions",
                        json=body,
                        headers=headers,
                        timeout=self.timeout,
                    )
                    if r.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                        await asyncio.sleep(0.5)
                        continue
                    r.raise_for_status()
                    content = r.json()["choices"][0]["message"].get("content")
                    if not content:
                        raise BrainError("empty reply")
                    return content
        except (httpx.HTTPError, TimeoutError, KeyError, ValueError) as e:
            raise BrainError(_why(e)) from e
        raise BrainError("no reply")


class NimPlanner(Nim):
    """Plans a simple laptop task. A step can be a whole story to type, and must come out as exact JSON."""

    timeout = 12.0
    max_tokens = 2000
    temperature = 0.0


class Local:
    name = "local"
    timeout = 45.0
    num_predict = 250
    keep_alive = "30m"
    options: dict[str, float] = {}  # sampling settings sent to Ollama on top of num_predict

    def __init__(self, s: Settings):
        self.s = s

    @property
    def model(self) -> str:
        return self.s.ahmad_local_model

    async def ask(self, system: str, messages: Messages) -> str:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "think": False,
            "keep_alive": self.keep_alive,
            "options": {"num_predict": self.num_predict, **self.options},
        }
        try:
            async with httpx.AsyncClient() as c:
                r = await c.post(f"{self.s.ahmad_ollama_url}/api/chat", json=body, timeout=self.timeout)
                r.raise_for_status()
                content = r.json()["message"]["content"]
        except (httpx.HTTPError, KeyError, ValueError) as e:
            raise BrainError(_why(e)) from e
        if not content.strip():
            raise BrainError("empty reply")
        return content


class Labeller(Local):
    """A local model (`ahmad_label_model`, else the chat model) asked one yes/no question: a short answer."""

    name = "label"
    # measured with llama3.1:8b on this CPU: warm answers 1.8 s median, 2.5 s at worst (docs/benchmarks.md).
    # Past this it fails open: the request carries on and labelling pauses for a minute.
    timeout = 4.0
    num_predict = 3
    options = {"temperature": 0}  # the same request should get the same label every time
    keep_alive = "24h"  # a cold 8B load takes about 19 s, so a turn after a quiet spell would go unlabelled

    @property
    def model(self) -> str:
        return self.s.ahmad_label_model or self.s.ahmad_local_model

    async def load(self) -> bool:
        """Load the model without asking anything. Ollama abandons a load when its caller gives up, so the 4 s
        question never gets a cold model into memory by itself."""
        body = {"model": self.model, "keep_alive": self.keep_alive}
        try:
            async with httpx.AsyncClient() as c:
                r = await c.post(f"{self.s.ahmad_ollama_url}/api/generate", json=body, timeout=120)
                r.raise_for_status()
        except httpx.HTTPError:
            return False  # Ollama is not up (yet): the next failed question tries again
        return True


class TaskLabel(Labeller):
    """The same question about a laptop task. No answer hands the whole task to the small local planner, which
    gets steps wrong, so this waits out a model that Windows has paged out."""

    timeout = 30.0


class ScreenLabel(Labeller):
    """The same question about what is on the screen. That is far longer text, so it gets longer."""

    timeout = 40.0  # 100 lines took 16 s on this CPU


class Planner(Labeller):
    """Plans the laptop steps that have to stay on the laptop. The 3B chat model wandered off the task and
    made actions up, so this is the label's 8B model, given room to write a whole step."""

    name = "local"
    timeout = 90.0  # a first step took 21 s on this CPU
    num_predict = 300


# what a Windows program needs to find itself, its profile and a temp folder. Nothing that holds a key.
CHILD_ENV = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "USERNAME", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "TEMP", "TMP",
)  # fmt: skip


def scrubbed_env() -> dict[str, str]:
    """Claude never sees the secrets: core's env holds every key, the child gets only these."""
    return {k: os.environ[k] for k in CHILD_ENV if k in os.environ}


def find_claude() -> str | None:
    """claude.exe from PATH. Never the npm `claude.cmd` shim, which would hand our arguments to cmd.exe to
    re-parse; never from the current folder, which Windows would otherwise search first."""
    for d in os.environ.get("PATH", "").split(os.pathsep):
        exe = Path(d.strip('"')) / "claude.exe"
        if exe.is_absolute() and exe.is_file():
            return str(exe)
    return None


class Claude:
    name = "claude"
    timeout = 120.0

    def __init__(self, s: Settings):
        self.s = s

    def launcher(self) -> list[str]:
        if (exe := find_claude()) is None:
            raise BrainError("claude.exe is not on PATH")
        return [exe]

    def command(self, system: str) -> list[str]:
        # --tools "": no shell, no file reads (so nothing under .ahmad). Not --bare: it logs out.
        return [
            *self.launcher(),
            "-p",
            "--output-format",
            "json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--model",
            self.s.ahmad_claude_model,
            "--system-prompt",
            system,
        ]

    async def ask(self, system: str, messages: Messages) -> str:
        # shortcut: the recent turns go in the prompt instead of --resume, so a reply stays in context
        # when the previous turn was answered by NIM or local; switch to --resume if prompts get long
        prompt = "\n".join(f"{'Owner' if m['role'] == 'user' else 'Ahmad'}: {m['content']}" for m in messages)
        cwd = self.s.ahmad_work if self.s.ahmad_work.is_dir() else Path.home()
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command(system),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=scrubbed_env(),
                cwd=cwd,
                creationflags=subprocess.CREATE_NO_WINDOW,  # core has no console; don't flash one up
            )
        except OSError as e:
            raise BrainError(f"claude CLI missing ({e})") from e
        try:
            async with asyncio.timeout(self.timeout):
                out, err = await proc.communicate(prompt.encode())
        except TimeoutError as e:
            raise BrainError("timed out") from e
        finally:
            if proc.returncode is None:  # timed out or cancelled by a halt
                proc.kill()
        try:
            res = json.loads(out)
        except ValueError as e:
            raise BrainError(f"exit {proc.returncode}: {err.decode(errors='replace')[:200]}") from e
        if res.get("is_error") or res.get("subtype") != "success" or not res.get("result"):
            # usage limits land here too; the router falls back and the footer says so
            raise BrainError(str(res.get("result") or res.get("subtype"))[:200])
        return res["result"]


_COMPLEX = re.compile(
    r"\b(plan|write|draft|explain|compare|analy[sz]e|summari[sz]e|help me|how do i|how should|code|debug|"
    r"email|essay|step by step|decide|should i|research|pros and cons)\b"
)
_PRIVATE = re.compile(  # the s also catches "bank's", which normalising turns into "banks"
    r"\b(password|pin|bank|medical|health|diary|private|secret|salary|nric|passport)s?\b"
)

# Owner decision, 2026-12-07: simple requests never fall back to Claude, which is kept for the heavy jobs.
CHAINS = {"claude": ["claude", "nim", "local"], "nim": ["nim", "local"], "local": ["local"]}
# Owner decision, 2026-12-13: a simple laptop task goes to the fast free model first. Unlike a chat reply,
# Claude does take over if it fails.
SIMPLE_TASK = ["nim", "claude", "local"]
TAKEOVER = ["claude", "local"]  # the rest of a task NIM failed: it is not asked again


def is_private(text: str) -> bool:
    """Anything that sounds private stays on the laptop: the local model only."""
    return bool(_PRIVATE.search(text.lower()))


def route(text: str, override: str | None = None) -> tuple[list[str], str]:
    """Pick a fallback chain. Private requests never leave the laptop, even on fallback and even when the
    owner named a remote brain: a spoken "use Claude" is not verified, and it would be the one way to send a
    private request out. "Do it locally" always works, because it can only keep a request at home."""
    low = text.lower()
    if is_private(low):
        return CHAINS["local"], f"private (owner asked for {override})" if override else "private"
    if override:
        return CHAINS[override], f"owner asked for {override}"
    if _COMPLEX.search(low) or len(low.split()) > 25:
        return CHAINS["claude"], "complex"
    return CHAINS["nim"], "simple"


def footer(chain: list[str], used: str) -> str:
    if used == chain[0]:
        return ""
    return f"{NAMES[chain[0]]} didn't answer, so {NAMES[used]} did."
