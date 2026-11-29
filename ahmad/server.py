"""`ahmad run`: the core service. JSON lines over a unix socket in /run/ahmad.

Frontend -> core:  {"type": "hear", "id": 1, "text": "what time is it"}
Core -> frontend:  {"type": "say", "id": 1, "text": "It's 9 p.m."} ... then {"type": "done", "id": 1}
Frontend -> core:  {"type": "hello", "alerts": true}   (subscribe to unprompted speech: reminders)
Core -> frontend:  {"type": "say", "id": null, "text": "Reminder: ...", "alert": true}   (subscribers only)

Only the owner's uid may connect (SO_PEERCRED). A hotkey press is physical presence, so a turn from the
owner counts as a verified speaker unless the frontend says otherwise: it sends "verified": false for
turns heard without a key press (the follow-up window), which can never loosen anything.
"""

from __future__ import annotations

import asyncio
import json
import os
import pwd
import socket
import sqlite3
import struct
from datetime import UTC, datetime, timedelta

from ahmad import intents
from ahmad.assistant import Assistant
from ahmad.core.config import Settings
from ahmad.core.store import audit, is_halted, now, open_store

MAX_LINE = 64 * 1024
LATE = timedelta(minutes=2)


def peer_uid(writer: asyncio.StreamWriter) -> int:
    sock: socket.socket = writer.get_extra_info("socket")
    _pid, uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid


class Server:
    def __init__(
        self,
        s: Settings,
        conn: sqlite3.Connection,
        assistant: Assistant | None = None,
        owner_uid: int | None = None,
    ):
        self.s, self.conn = s, conn
        self.a = assistant or Assistant(s, conn)
        self.owner_uid = pwd.getpwnam(s.ahmad_owner).pw_uid if owner_uid is None else owner_uid
        self.clients: set[asyncio.StreamWriter] = set()  # subscribed to alerts
        self.pending: set[asyncio.Task] = set()  # done messages for cancelled requests

    async def start(self) -> asyncio.Server:
        path = self.s.socket_path
        path.unlink(missing_ok=True)  # stale socket from a crash
        srv = await asyncio.start_unix_server(self.on_client, path, limit=MAX_LINE)
        # the owner reaches it through the setgid dir's group; connecting needs write permission
        os.chmod(path, 0o660)
        return srv

    async def on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        uid = peer_uid(writer)
        if uid != self.owner_uid:
            audit(self.conn, "core", "ipc.connect", "refused", uid=uid)
            writer.close()
            return
        try:
            while line := await reader.readline():
                try:
                    msg = json.loads(line)
                    if msg.get("type") == "hello" and msg.get("alerts") is True:
                        self.clients.add(writer)
                        continue
                    text, mid = str(msg["text"])[:2000], msg.get("id")
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if msg.get("type") != "hear":
                    continue
                if intents.is_kill(text):
                    # handled inline, never queued behind a brain call
                    await self.send(writer, {"type": "say", "id": mid, "text": self.a.halt()})
                    await self.send(writer, {"type": "done", "id": mid})
                    continue
                verified = msg.get("verified") is not False  # the frontend can only lower it
                task = asyncio.create_task(self.respond(writer, mid, text, verified))
                task.add_done_callback(lambda t, mid=mid: self._done_if_cancelled(t, writer, mid))
                self.a.track(task)
        except (ConnectionError, asyncio.LimitOverrunError, ValueError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()

    async def respond(self, writer: asyncio.StreamWriter, mid, text: str, verified: bool = True) -> None:
        try:
            async for line in self.a.hear(text, verified=verified):
                if line:
                    await self.send(writer, {"type": "say", "id": mid, "text": line})
        except Exception as e:  # one bad request must not take the service down
            audit(self.conn, "core", "core.error", "failed", error=repr(e)[:300])
            await self.send(
                writer, {"type": "say", "id": mid, "text": "Sorry, something went wrong on my side."}
            )
        # a cancelled request gets its done from _done_if_cancelled, even if it never started
        await self.send(writer, {"type": "done", "id": mid})

    def _done_if_cancelled(self, task: asyncio.Task, writer: asyncio.StreamWriter, mid) -> None:
        if task.cancelled():
            t = asyncio.ensure_future(self.send(writer, {"type": "done", "id": mid}))
            self.pending.add(t)
            t.add_done_callback(self.pending.discard)

    async def send(self, writer: asyncio.StreamWriter, msg: dict) -> bool:
        """True if the frontend took it."""
        if writer.is_closing():
            return False
        try:
            writer.write(json.dumps(msg).encode() + b"\n")
            await writer.drain()
            return True
        except ConnectionError:
            self.clients.discard(writer)
            return False

    async def deliver_due(self) -> int:
        """Speak due reminders. Held while halted or while no frontend has subscribed to alerts."""
        if not self.clients or is_halted(self.conn):
            return 0
        rows = self.conn.execute(
            "SELECT * FROM reminders WHERE delivered IS NULL AND cancelled IS NULL AND due <= ? ORDER BY due",
            (now(),),
        ).fetchall()
        sent = 0
        for r in rows:
            # sending can wait on a slow frontend, so check again before each one
            still_due = self.conn.execute(
                "SELECT 1 FROM reminders WHERE id=? AND delivered IS NULL AND cancelled IS NULL", (r["id"],)
            ).fetchone()
            if not still_due:
                continue
            text = r["text"]
            if datetime.now(UTC) - datetime.fromisoformat(r["due"]) > LATE:
                text = f"I missed this one earlier. {text}"
            took = False
            for w in list(self.clients):
                if is_halted(self.conn):
                    return sent  # whatever is left stays due for after the resume
                took |= await self.send(w, {"type": "say", "id": None, "text": text, "alert": True})
            if took:  # if no frontend took it, it stays due for the next one that subscribes
                self.conn.execute("UPDATE reminders SET delivered=? WHERE id=?", (now(), r["id"]))
                audit(self.conn, "core", "message.owner", "delivered", 1, reminder=r["id"])
                sent += 1
        return sent

    async def reminder_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                await self.deliver_due()
            except sqlite3.Error as e:
                audit(self.conn, "core", "core.error", "failed", error=repr(e)[:300])


async def serve(s: Settings) -> None:
    conn = open_store(s.db_path)
    server = Server(s, conn)
    srv = await server.start()
    audit(conn, "core", "core.start", "started")
    async with srv:
        await asyncio.gather(srv.serve_forever(), server.reminder_loop())
