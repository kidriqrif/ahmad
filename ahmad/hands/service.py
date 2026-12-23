"""`ahmad-handsw`: hands' pipe. One client (core), one request at a time. Closing the pipe stops the task.

    {"id", "op": "hello", "watch": true}                        a task starts: real input will end it
    {"id", "op": "identify", "kind", "args"}                    -> class, digest, summary; touches nothing
    {"id", "op": "perform", "kind", "args", "digest", "expires", "level"}  -> text
    {"id", "op": "halt"}
Replies are {"id", "ok": true, ...} or {"id", "ok": false, "error": code, "why": what to tell the owner}.

The log holds ids, kinds, classes and results: never typed text, never anything read off the screen.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess  # noqa: S404 (restarts this same program)
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ahmad.core import pipes, win32
from ahmad.hands import rules
from ahmad.hands.kinds import Kinds
from ahmad.hands.rules import Refused

MAX_LINE = 64 * 1024
BRAKE = 120  # changes in a minute: a runaway loop, not a person's request
HUNG_LIMIT = 3  # after this many calls that never came back, start over
SECONDS = {"act.shell": 70}  # how long a request may take before its worker is given up on
OWNER_STOPPED = {
    "halted": "I stopped.",
    "interrupted": "You touched the mouse or keyboard, so I stopped.",
    "unwatched": "I can't watch your mouse and keyboard, so I won't start.",
}


def restart() -> None:
    subprocess.Popen([sys.executable, "-m", "ahmad.hands", "--after", "2"], creationflags=0x08000000)  # noqa: S603
    os._exit(0)  # a thread stuck inside a frozen program never lets a normal exit finish


class Hands:
    def __init__(self, desktop, accepted: set[str], restart: Callable[[], None] = restart):
        self.desktop, self.accepted, self.restart = desktop, accepted, restart
        self.kinds = Kinds(desktop)
        self.pool = self._new_pool()
        self.hung = 0
        # the connection being served. Only core can connect, and it runs one task at a time, so a new
        # connection means the old one has finished or is dying: it is let go, not waited for.
        self.client: tuple[asyncio.StreamWriter, Callable[[str], None]] | None = None
        self.changes: deque[float] = deque()

    def _new_pool(self) -> ThreadPoolExecutor:
        return ThreadPoolExecutor(max_workers=1, initializer=self.desktop.start_thread)

    # ---- one connection ----------------------------------------------------------------------------------

    async def on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        loop = asyncio.get_running_loop()
        stop = threading.Event()  # what the running request's worker watches: each request has its own
        stopped = asyncio.Event()  # the same, for the loop
        why = ["halted"]
        job: asyncio.Task | None = None
        unwatch = None
        mine = False

        def end(reason: str) -> None:
            if not stopped.is_set():
                why[0] = reason
                stop.set()
                stopped.set()

        try:
            while line := await reader.readline():
                if not mine:  # Windows can only name a client once something has been read from it
                    if pipes.peer_sid(writer) not in self.accepted:
                        print("refused a client that is not core")
                        break
                    if self.client is not None:
                        before, let_go = self.client
                        let_go("halted")
                        before.close()
                    self.client, mine = (writer, end), True
                try:
                    msg = json.loads(line)
                    op, mid = msg["op"], msg.get("id")
                except (ValueError, KeyError, TypeError):
                    continue
                if op == "halt":
                    end("halted")
                    await self._send(writer, {"id": mid, "ok": True})
                elif op == "hello":
                    if msg.get("watch") and unwatch is None:
                        try:
                            unwatch = self.desktop.watch(
                                lambda *_: loop.call_soon_threadsafe(end, "interrupted")
                            )
                        except OSError:  # never carry on unwatched: this connection is over
                            end("unwatched")
                    reply = {"ok": True}
                    if stopped.is_set():
                        reply = {"ok": False, "error": why[0], "why": OWNER_STOPPED[why[0]]}
                    await self._send(writer, {"id": mid, **reply})
                elif job is not None and not job.done():
                    busy = {"id": mid, "ok": False, "error": "busy", "why": "My hands are busy."}
                    await self._send(writer, busy)
                else:
                    stop = threading.Event()  # end() sets whichever is current
                    job = asyncio.create_task(self._serve(writer, msg, stop, stopped, why))
        except (OSError, ValueError, asyncio.LimitOverrunError):
            pass
        finally:
            end("halted")  # the pipe is gone: fail stopped
            if unwatch is not None:
                unwatch()
            if job is not None:
                await asyncio.wait([job])
            if mine and self.client and self.client[0] is writer:
                self.client = None
            writer.close()

    async def _send(self, writer: asyncio.StreamWriter, msg: dict) -> None:
        if writer.is_closing():
            return
        try:
            writer.write(json.dumps(msg, ensure_ascii=False).encode("utf-8", errors="replace") + b"\n")
            await writer.drain()
        except ConnectionError:
            pass

    async def _serve(self, writer, msg: dict, stop, stopped: asyncio.Event, why: list[str]) -> None:
        mid, kind = msg.get("id"), str(msg.get("kind"))[:40]

        def stopped_reply() -> dict:
            return {"ok": False, "error": why[0], "why": OWNER_STOPPED[why[0]]}

        if stopped.is_set():
            await self._send(writer, {"id": mid, **stopped_reply()})
            return
        work = asyncio.get_running_loop().run_in_executor(self.pool, self.handle, msg, stop)
        work.add_done_callback(lambda f: f.cancelled() or f.exception())  # an abandoned one fails quietly
        halt = asyncio.create_task(stopped.wait())
        done, _ = await asyncio.wait(
            {work, halt}, timeout=SECONDS.get(kind, 20), return_when=asyncio.FIRST_COMPLETED
        )
        halt.cancel()
        if stopped.is_set():
            # a program we started is killed within this; a call stuck in a frozen window is thrown away
            if not (await asyncio.wait({work}, timeout=0.5))[0]:
                self._abandon()
            reply = stopped_reply()
        elif work not in done:
            stop.set()  # the abandoned thread runs on: it must not finish what is reported as failed
            self._abandon()
            reply = {"ok": False, "error": "failed", "why": "That program isn't answering."}
        elif work.cancelled():  # it was queued behind a stuck call when those threads were thrown away
            reply = {"ok": False, "error": "failed", "why": "I was still busy. Ask me again."}
        else:
            try:
                reply = {"ok": True, **work.result()}
            except Refused as e:
                reply = {"ok": False, "error": e.code, "why": str(e)}
            except Exception as e:  # one bad request must not take hands down
                print(f"{mid} {kind} {type(e).__name__}")  # the type only: a message can quote the screen
                reply = {"ok": False, "error": "failed", "why": "That didn't work."}
        print(f"{mid} {msg.get('op')} {kind} {reply.get('class', '')} {reply.get('error', 'ok')}")
        await self._send(writer, {"id": mid, **reply})

    def _abandon(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.pool = self._new_pool()
        # the stuck thread may yet wake and hand out refs: let it write them where nobody reads
        self.kinds = Kinds(self.desktop)
        self.hung += 1
        if self.hung >= HUNG_LIMIT:
            self.restart()

    # ---- one request, on the worker thread ---------------------------------------------------------------

    def handle(self, msg: dict, stop: threading.Event) -> dict:
        op, kind, args = msg.get("op"), msg.get("kind"), msg.get("args") or {}
        if op not in ("identify", "perform") or not isinstance(kind, str):
            raise Refused("unidentifiable", "I don't know how to do that.")
        target = self.kinds.identify(kind, args)
        cls = rules.classify(kind, name=target.name, place=target.place, program=target.program)
        digest = rules.digest(kind, args, target.identity)
        if op == "identify":
            return {"class": cls, "digest": digest, "summary": target.summary}
        # V0: no sending, no spending, and nothing the gate put at level 3
        if cls in ("send", "spend"):
            raise Refused(cls, "That would send or pay, so that button is yours to press.")
        level = msg.get("level")
        if type(level) is not int or level > 2:
            raise Refused("refused", "That needs your okay, and I can't take one for this yet.")
        if msg.get("digest") != digest:
            raise Refused("mismatch", "That changed before I could do it.")
        expires = msg.get("expires")
        if not isinstance(expires, (int, float)) or not time.time() <= expires <= time.time() + 10:
            raise Refused("expired", "That took too long, so I haven't done it.")
        if stop.is_set():
            raise Refused("halted", OWNER_STOPPED["halted"])
        if cls == "change":
            self._brake()
        return {"class": cls, "text": target.run(stop)}

    def _brake(self) -> None:
        now = time.monotonic()
        while self.changes and now - self.changes[0] > 60:
            self.changes.popleft()
        if len(self.changes) >= BRAKE:
            raise Refused("brake", "I was changing far too much, far too fast, so I've stopped.")
        self.changes.append(now)


async def run(desktop) -> None:
    core = win32.account_sid(os.environ.get("AHMAD_CORE_USER", "ahmad")) or win32.current_sid()
    address = os.environ.get("AHMAD_HANDS_PIPE") or pipes.HANDS_PIPE
    hands = Hands(desktop, {core})
    try:
        server = await pipes.serve(address, hands.on_client, allow=core, limit=MAX_LINE)
    except pipes.PipeTaken:
        print("hands is already running")
        return
    print("hands ready")
    async with server:
        await server.serve_forever()


def main() -> None:
    from ahmad.core.logfile import log_to
    from ahmad.hands.desktop import Desktop

    if sys.argv[1:2] == ["--after"]:  # a restart: let the old one let go of the pipe
        time.sleep(float(sys.argv[2]))
    if sys.stderr is None:  # started at sign-in with no console
        log_to(Path(os.environ["LOCALAPPDATA"]) / "Ahmad" / "hands.log")
    asyncio.run(run(Desktop()))
