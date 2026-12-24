"""Talks to ahmad core over its named pipe. Stdlib only, so `ahmad-voice send` works without the voice
extra."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
from collections.abc import AsyncIterator, Callable

from ahmad.core import pipes


class CoreClient:
    def __init__(self, pipe: str | None = None, trusted: set[str] | None = None):
        # AHMAD_PIPE must be set in the owner's own environment: this program cannot read the core's ahmad.env
        self.pipe, self.trusted = (
            pipe or os.environ.get("AHMAD_PIPE") or pipes.CORE_PIPE,
            trusted,
        )  # trusted: SIDs that may be on the other end
        self.ids = itertools.count(1)
        self.replies: dict[int, asyncio.Queue] = {}
        self.alerts: asyncio.Queue[str] = asyncio.Queue()  # reminders and other unprompted speech
        # called with ("you" or "ahmad", text) for a voice turn another frontend is having: shown, not spoken
        self.on_heard: Callable[[str, str, object], None] | None = None
        # called with what core asks to be shown (a page of intents.PAGES); unset means nothing happens
        self.on_show: Callable[[str], None] | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.reader_task: asyncio.Task | None = None

    async def connect(self, alerts: bool = False) -> None:
        """alerts=True subscribes to reminders; only a frontend that will speak them should."""
        reader, self.writer = await pipes.connect(self.pipe, limit=64 * 1024, trusted=self.trusted)
        self.reader_task = asyncio.create_task(self._read(reader))
        if alerts:
            await self._send({"type": "hello", "alerts": True})

    async def _send(self, msg: dict) -> None:
        self.writer.write(json.dumps(msg).encode() + b"\n")
        await self.writer.drain()

    @property
    def connected(self) -> bool:
        return self.writer is not None and not self.writer.is_closing() and not self.reader_task.done()

    async def _read(self, reader: asyncio.StreamReader) -> None:
        try:
            while line := await reader.readline():  # ends, or raises OSError, when core goes away
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("type") == "heard":
                    if (
                        self.on_heard
                        and isinstance(msg.get("text"), str)
                        and msg.get("who") in ("you", "ahmad")
                    ):
                        self.on_heard(msg["who"], msg["text"], msg.get("turn"))
                elif msg.get("type") == "show":  # no id: never an answer to an ask or a dash
                    if self.on_show and isinstance(msg.get("what"), str):
                        with contextlib.suppress(Exception):  # a broken callback must not stop the reader
                            self.on_show(msg["what"])
                elif msg.get("alert") is True and msg.get("text"):
                    await self.alerts.put(msg["text"])
                elif (q := self.replies.get(msg.get("id"))) is not None:
                    await q.put(msg)
                # anything else answers a request we've given up on (a barge-in): drop it
        finally:
            for q in self.replies.values():  # wake anyone waiting on a reply
                await q.put({"type": "lost"})

    async def ask(self, text: str, verified: bool = True, voice: bool = False) -> AsyncIterator[str]:
        """Send one transcript and yield each line Ahmad says back. verified=False for speech heard
        without a key press, so it can never loosen anything. voice=True lets core show the turn in the
        chat window."""
        mid = next(self.ids)
        q: asyncio.Queue = asyncio.Queue()
        self.replies[mid] = q
        try:
            msg = {"type": "hear", "id": mid, "text": text}
            if not verified:
                msg["verified"] = False
            if voice:
                msg["voice"] = True
            await self._send(msg)
            while (msg := await q.get())["type"] != "done":
                if msg["type"] == "lost":
                    raise ConnectionError("core went away")
                if msg.get("text"):
                    yield msg["text"]
        finally:
            self.replies.pop(mid, None)

    async def dash(self, timeout: float = 5) -> dict | None:
        """One status snapshot for the window's dashboard, or None if not connected or core is silent. Its
        reply comes back by id like an `ask` reply, so it never touches alerts or other requests."""
        if not self.connected:
            return None
        mid = next(self.ids)
        q: asyncio.Queue = asyncio.Queue()
        self.replies[mid] = q
        try:
            async with asyncio.timeout(timeout):
                await self._send({"type": "dash", "id": mid})
                msg = await q.get()
        except (TimeoutError, OSError):
            return None
        finally:
            self.replies.pop(mid, None)
        data = msg.get("data")
        return data if msg.get("type") == "dash" and isinstance(data, dict) else None

    async def close(self) -> None:
        if self.writer:
            self.writer.close()
        if self.reader_task:
            self.reader_task.cancel()
