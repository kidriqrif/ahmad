"""The brains (Claude CLI and NVIDIA NIM), all online, and the router that picks between them."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
import time
from collections.abc import Callable, Coroutine
from pathlib import Path

import httpx

from ahmad.core.config import Settings

Messages = list[dict[str, str]]
MAX_EVENT = 4 * 1024 * 1024  # bytes: one line of what the Claude CLI prints
NAMES = {"claude": "Claude", "nim": "NIM", "haiku": "Haiku"}


_TROUBLE = re.compile(  # whole fixed words only: an open end could carry the owner's own words along
    r"\b(?:(?:usage|session|weekly|hour|rate) limit|api error: \d{3}|invalid api key|log ?in|"
    r"authenticat(?:e|ion)|credit balance|overloaded|prompt is too long|"
    r"error_max_turns|error_during_execution)\b|/login",
    re.IGNORECASE,
)


class BrainError(Exception):
    pass


class RateLimited(BrainError):
    """Not asked: our own count of requests is used up for a few seconds."""


def _why(e: Exception) -> str:
    """Error name plus HTTP status: what the audit log keeps of a failed request, so a 429 shows as one."""
    if isinstance(e, httpx.HTTPStatusError):
        return f"{type(e).__name__} {e.response.status_code}"
    return type(e).__name__


def _known(said: str) -> str:
    """The part of Claude's error that names the trouble. The rest may repeat the request, and the audit log
    keeps this for good."""
    found = _TROUBLE.search(said)
    return found[0].lower() if found else "no reason I know"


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
    again: float | None = 2.5  # no answer by then: ask once more, and take whichever comes first
    max_tokens = 400
    temperature = 0.5

    def __init__(self, s: Settings, bucket: TokenBucket | None = None):
        self.s = s
        self.bucket = bucket or TokenBucket()

    async def ask(self, system: str, messages: Messages) -> str:
        if self.s.nvidia_api_key is None:
            raise BrainError("no NVIDIA key")
        if (wait := self.bucket.try_take()) > 0:
            raise RateLimited(f"rate limit, next slot in {wait:.0f}s")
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
            async with asyncio.timeout(self.timeout) as limit, httpx.AsyncClient() as c:
                return await self._first(lambda: self._post(c, body, headers, limit.when()))
        # the last three: an answer of the wrong shape, e.g. "choices": [] or null
        except (
            httpx.HTTPError,
            TimeoutError,
            KeyError,
            ValueError,
            IndexError,
            TypeError,
            AttributeError,
        ) as e:
            raise BrainError(_why(e)) from e

    async def _first(self, post: Callable[[], Coroutine[None, None, str]]) -> str:
        """The first answer of up to two requests. Now and then NVIDIA lets one hang while the next is
        answered in a second (1 in 36, 2026-12-29), so a slow one gets company instead of a longer wait."""
        tries = [asyncio.create_task(post())]
        try:
            done, _ = await asyncio.wait(tries, timeout=self.again)
            if not done and not self.bucket.try_take():
                tries.append(asyncio.create_task(post()))
            for i, answer in enumerate(asyncio.as_completed(tries), 1):
                try:
                    return await answer
                except Exception:
                    if i == len(tries):
                        raise
        finally:
            for t in tries:
                t.cancel()
            await asyncio.gather(*tries, return_exceptions=True)  # ended before their client closes

    async def _post(self, c: httpx.AsyncClient, body: dict, headers: dict[str, str], end: float) -> str:
        url = f"{self.s.ahmad_nim_url}/chat/completions"
        r = await c.post(url, json=body, headers=headers, timeout=self.timeout)
        # too late to wait for another try: say what went wrong, not that time ran out
        in_time = asyncio.get_running_loop().time() + 0.5 < end
        if in_time and r.status_code in (429, 500, 502, 503, 504):
            await asyncio.sleep(0.5)  # first, so that a try cancelled meanwhile has taken nothing
            if not self.bucket.try_take():
                r = await c.post(url, json=body, headers=headers, timeout=self.timeout)
        r.raise_for_status()
        content = r.json()["choices"][0]["message"].get("content")
        if not content:
            raise BrainError("empty reply")
        return content


class NimPlanner(Nim):
    """Plans a simple laptop task. A step can be a whole story to type, and must come out as exact JSON."""

    timeout = 12.0
    again = None  # a long plan takes that long by itself
    max_tokens = 2000
    temperature = 0.0


class NimJudge(Nim):
    """Says in one word whether a request needs the laptop."""

    max_tokens = 5
    temperature = 0.0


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
    model: str | None = None  # None: ahmad_claude_model
    effort: str | None = None  # None: what the CLI does by itself
    tools = ""  # no shell, no file reads (so nothing under .ahmad)

    def __init__(self, s: Settings):
        self.s = s

    def launcher(self) -> list[str]:
        if (exe := find_claude()) is None:
            raise BrainError("claude.exe is not on PATH")
        return [exe]

    def command(self, system: str) -> list[str]:
        # not --bare: it logs out
        return [
            *self.launcher(),
            "-p",
            "--output-format",
            "json",
            "--tools",
            self.tools,
            "--strict-mcp-config",
            "--no-session-persistence",
            "--model",
            self.model or self.s.ahmad_claude_model,
            "--system-prompt",
            system,
            *(["--effort", self.effort] if self.effort else []),
            *(["--allowedTools", self.tools] if self.tools else []),  # else each use asks, and nobody answers
        ]

    async def ask(
        self,
        system: str,
        messages: Messages,
        heard: Callable[[str], None] | None = None,
        files: list[dict] | None = None,
    ) -> str:
        """`heard` gets all that is written so far, each time there is more. `files`: scans and pictures to
        look at, as content blocks of the Claude API."""
        # shortcut: the recent turns go in the prompt instead of --resume, so a reply stays in context
        # when the previous turn was answered by NIM or local; switch to --resume if prompts get long
        prompt = "\n".join(f"{'Owner' if m['role'] == 'user' else 'Ahmad'}: {m['content']}" for m in messages)
        cwd = self.s.ahmad_work if self.s.ahmad_work.is_dir() else Path.home()
        command = self.command(system)
        if heard or files:
            command[command.index("json")] = "stream-json"
            command.append("--verbose")
        if heard:
            command.append("--include-partial-messages")
        if files:
            command += ["--input-format", "stream-json"]
            content = [*files, {"type": "text", "text": prompt}]
            prompt = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=scrubbed_env(),
                cwd=cwd,
                creationflags=subprocess.CREATE_NO_WINDOW,  # core has no console; don't flash one up
                limit=MAX_EVENT,
            )
        except OSError as e:
            raise BrainError(f"claude CLI missing ({e})") from e
        try:
            async with asyncio.timeout(self.timeout):
                if heard or files:
                    out, err = await self._follow(proc, prompt, heard)
                else:
                    out, err = await proc.communicate(prompt.encode())
        except TimeoutError as e:
            raise BrainError("timed out") from e
        finally:
            if proc.returncode is None:  # timed out or cancelled by a halt
                proc.kill()
        try:
            res = json.loads(out)
        except ValueError as e:
            raise BrainError(f"exit {proc.returncode}: {_known(err.decode(errors='replace'))}") from e
        if res.get("is_error") or res.get("subtype") != "success" or not res.get("result"):
            # usage limits land here too; the router falls back and the footer says so
            raise BrainError(_known(str(res.get("result") or res.get("subtype"))))
        return res["result"]

    @staticmethod
    async def _follow(proc, prompt: str, heard: Callable[[str], None] | None) -> tuple[bytes, bytes]:
        """communicate(), one event a line: (the last one, which holds the whole answer; the errors)."""

        async def read() -> bytes:
            last, text = b"", ""
            while line := await proc.stdout.readline():
                try:
                    event = json.loads(line)
                    if event["type"] == "result":
                        last = line
                    elif heard and event["type"] == "stream_event":
                        if more := event["event"].get("delta", {}).get("text"):
                            text += more
                            heard(text)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
            return last

        async def write() -> None:
            with contextlib.suppress(ConnectionError):  # it ended early: its own error says why
                proc.stdin.write(prompt.encode())
                await proc.stdin.drain()
            proc.stdin.close()

        out, err, _ = await asyncio.gather(read(), proc.stderr.read(), write())
        await proc.wait()
        return out, err


class ClaudeTeam(Claude):
    """Works on Laree. A plan took over 120 s by itself and 17 s with this, equally good (2026-12-26)."""

    effort = "medium"


class ClaudeAgent(Claude):
    """Works as one of the owner's agents (agents.py). `tools`: the web ones it may use, or ""."""

    timeout = 420.0  # one that reads a dozen pages takes minutes
    effort = "medium"

    def __init__(self, s: Settings, tools: str = ""):
        super().__init__(s)
        self.tools = tools


class Haiku(Claude):
    """Stands in for NIM while NVIDIA is down."""

    name = "haiku"
    timeout = 30.0
    model = "haiku"


_COMPLEX = re.compile(
    r"\b(plan|write|draft|explain|compare|analy[sz]e|summari[sz]e|help me|how do i|how should|code|debug|"
    r"email|essay|step by step|decide|should i|research|pros and cons)\b"
)
_PRIVATE = re.compile(  # the s also catches "bank's", which normalising turns into "banks"
    r"\b(password|pin|bank|medical|health|diary|private|secret|salary|nric|passport)s?\b"
)

# Simple requests stay off Claude, which is kept for the heavy jobs (owner, 2026-12-07), except that Haiku
# answers them while NIM is down (owner, 2026-12-14).
CHAINS = {"claude": ["claude", "nim"], "nim": ["nim", "haiku"]}
# Owner decision, 2026-12-13: a simple laptop task goes to the fast free model first. Unlike a chat reply,
# Claude does take over if it fails.
SIMPLE_TASK = ["nim", "claude"]
TAKEOVER = ["claude"]  # the rest of a task NIM failed: it is not asked again

# Keys and tokens open accounts, so no brain is shown one. A screen or a terminal is where they turn up.
_KEY_SHAPED = re.compile(
    r"nvapi-[\w-]{12,}|\bsk-[\w-]{16,}|\b\d{8,10}:[\w-]{30,}|\bgh[pousr]_\w{20,}|github_pat_\w{20,}"
    r"|\bgsk_\w{20,}|\bAKIA[0-9A-Z]{16}\b|\bAIza[\w-]{30,}|\bxox[abprs]-[\w-]{10,}"
    r"|\beyJ(?:[\w-]{8,1000}\.[\w-]{8,}\.[\w-]{8,}|[\w-]{1001}[\w.-]*)"  # one that long is hidden unread
    r"|(?:api[_-]?key|secret|token|passwd)['\"]?\s*[:=]\s*['\"]?[\w./+-]{12,}",
    re.I,
)
# only the first line of a private key can be matched, so the whole text goes
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY", re.I)


def hide_keys(text: str) -> str:
    """`text` as a brain may see it."""
    if _PRIVATE_KEY.search(text):
        return "[private key hidden]"
    return _KEY_SHAPED.sub("[key hidden]", text)


def is_private(text: str) -> bool:
    """Sounds private, so a reply about it is not sent on to the phone (see texting.py)."""
    return bool(_PRIVATE.search(text.lower()))


def route(text: str, override: str | None = None) -> tuple[list[str], str]:
    """Pick a fallback chain: the one the owner named, else by how hard the request looks."""
    low = text.lower()
    if override:
        return CHAINS[override], f"owner asked for {override}"
    if _COMPLEX.search(low) or len(low.split()) > 25:
        return CHAINS["claude"], "complex"
    return CHAINS["nim"], "simple"


def footer(chain: list[str], used: str) -> str:
    if used == chain[0]:
        return ""
    return f"{NAMES[chain[0]]} didn't answer, so {NAMES[used]} did."
