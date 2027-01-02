"""Texting Ahmad from Telegram, for when the owner is away from the laptop.

Core asks Telegram for new messages with one long request at a time. A message counts only if it is a plain
text, a voice note, or a file or photo for one of the owner's agents, sent by the owner's own account in a
private chat with the bot. Everything else is ignored without a reply, and only a count of it is logged, never
the text. A voice note is turned into text on this laptop (core/noteproc.py) and then counts as that text.

A counted text does everything a key press at the laptop does, and is answered in full (owner, 2026-12-30:
that phone is only for Ahmad, see Assistant.phone_trusted). Once the owner has limited the phone, a "yes",
"carry on" and every rule that loosens something only work at the laptop, and a reply goes to Telegram only if
the turn was judged free of private details. Otherwise the answer is kept for the laptop, where it is spoken
and shown like a reminder, and Telegram gets one fixed line.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import subprocess
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path, PureWindowsPath

import httpx

from ahmad import agents, intents
from ahmad.assistant import (
    FACT_UNVERIFIED,
    FACTS_FORGOTTEN,
    KEY_SAID,
    LAPTOP_NOT_BY_TEXT,
    LAREE_UNVERIFIED,
    NAME_FORGOTTEN,
    NAME_UNVERIFIED,
    NO_LOCAL,
    NOT_VERIFIED,
    YES_UNVERIFIED,
    Assistant,
)
from ahmad.brains import hide_keys
from ahmad.computer import BUSY, HALTED
from ahmad.core import callmodels, noteproc, notify
from ahmad.core.config import Settings
from ahmad.core.store import audit, get_state, is_halted, set_state

OFFSET = "telegram.offset"  # the id of the next message to ask for: a handled text is never handled twice
LONG_POLL = 50  # seconds Telegram holds a request open while it waits for a message
STALE = 600  # a text older than this when it is read (core was off) is not acted on
MAX_IN = 2000  # characters; the same limit as the pipe
IGNORED_EVERY = 600  # seconds between audit rows for ignored messages
FETCH_SECONDS = 60
# a 106 second note took 188 s on the owner's busy laptop (2026-12-26); a typed "stop" still cancels it
NOTE_SECONDS = 600
# a path as getFile gives it ("voice/file_1.oga"): nothing that could change the request address
FILE_PATH = re.compile(r"(?:[\w-]+/)*[\w-]+(?:\.\w+)?", re.ASCII)

WAITING = "The answer is waiting on the laptop."
# added to a held question: a yes at the laptop only answers what the laptop itself asked
ASK_THERE = "To say yes at the laptop, first ask me what's waiting."
STOPPED = "Okay, I've stopped everything. Only the laptop can bring me back."
HELLO = (
    "Ahmad here. Text me what you would say out loud. A yes, carry on and loosening rules need the laptop."
    ' Text "call me" and I\'ll ring you.'
)
HELLO_TRUSTED = 'Ahmad here. Text me what you would say out loud. Text "call me" and I\'ll ring you.'
ANSWERED = "What that was for isn't waiting any more."  # as when "yes" was sent twice
UNSURE = "I'm not sure what that was for, so I haven't counted it."  # a reminder came in between
# added to an answer that Telegram did not take at first: by then the question in it is no longer open
ASK_FIRST = "To answer that, first text me: what's waiting."
CALLING = "Calling you now."
ON_A_CALL = "We're already on a call, or I'm just ringing you."
CANT_CALL = "I can't make calls right now. Calls may be switched off, or still starting up."
CALL_FAILED = "Sorry, the call didn't work. Try again in a minute."
NON_TEXT = "I only read text and voice notes, and files or photos for my agents."
MAX_FILE = 20 * 1024 * 1024  # bytes: a bot is given no bigger ones. For all files sent together, too
ALBUM_WAIT = 2.0  # seconds for the rest of the files that were sent together: each is a message of its own
FILE_WAIT = 1800  # seconds that files wait for the name of the agent they are for
NO_FILES = "I don't take files from this phone while it's limited."
FILE_KIND = (
    "I can't read that kind of file. Send a PDF, Word (.docx), Excel (.xlsx), text, CSV, recording "
    "(MP3, M4A, WAV, OGG, FLAC), photo, or a Claude Code chat (.jsonl) for my agent coach."
)
FILE_TOO_BIG = "That is too big for me: 20 MB at most."
FILE_FOR = (
    "Which of my agents is that for? Say its name and the job, like: contract reader, what am I signing?"
)
FILE_REPLACED = "It takes the place of what you sent before."
FILE_LATE = (
    "That one came after I had begun with the others, so it's not in that job. Send it again by itself."
)
FILE_UNSAVED = "I couldn't save that in my agents' folder, so I've done nothing with it."
NOTE_TOO_LONG = (
    f"That voice note is too long for me (over {noteproc.MAX_SECONDS} seconds or "
    f"{noteproc.MAX_BYTES // (1024 * 1024)} MB)."
)
NOTES_NOT_SET_UP = "Voice notes aren't set up on the laptop yet. Text me instead."
NOT_UNDERSTOOD = "I couldn't make out any words. Please send it again."
TOO_LONG = f"That is too long for me (over {MAX_IN} characters)."
MISSED = "I was off when you sent that, so I did not act on it. Send it again if you still need it."
FAILED = "Sorry, something went wrong on my side."
# lines from the assistant that hold nothing private, reworded for a phone instead of a key press
FIXED = {
    HALTED: "I'm stopped right now. Only the laptop can bring me back.",
    NOT_VERIFIED: "That only works at the laptop, so I've left things as they are.",
    YES_UNVERIFIED: "A yes only counts at the laptop. Ask me there what's waiting.",
    NAME_UNVERIFIED: "I only take your name at the laptop, so I haven't saved it.",
    NAME_FORGOTTEN: NAME_FORGOTTEN,
    FACT_UNVERIFIED: "Things about you only work at the laptop, so I've left them as they are.",
    FACTS_FORGOTTEN: FACTS_FORGOTTEN,
    LAREE_UNVERIFIED: "I only change that at the laptop, so I've left it as it is.",
    LAPTOP_NOT_BY_TEXT: LAPTOP_NOT_BY_TEXT,
    BUSY: BUSY,
}
FORWARDED = ("forward_origin", "forward_date", "forward_from", "forward_from_chat", "via_bot")


Say = Callable[[str], Awaitable[None]]


class Texting:
    def __init__(
        self,
        s: Settings,
        conn,
        assistant: Assistant,
        hold: Callable[[str], None],
        call: Callable[[Say], str],  # Server.call_me
    ):
        self.s, self.conn, self.a, self.hold, self.call = s, conn, assistant, hold, call
        self.owner = int(notify.chat_of(s))
        self.lock = asyncio.Lock()  # turns are answered in the order they arrived
        self.hearing = asyncio.Lock()  # one voice note at a time: each loads the speech model
        self.turns: set[asyncio.Task] = set()
        self.albums: dict[str, list[dict]] = {}  # files that were sent together, while more may come
        self.closed: deque[str] = deque(maxlen=50)  # of those, the ones that were begun with
        # files that nobody was named for: them, what was said with them, and until when they wait
        self.waiting: tuple[list[tuple[str, bytes]], str, float] | None = None
        self.ignored = 0
        self.ignored_at = float("-inf")
        self.failing = False
        self.transport: httpx.AsyncBaseTransport | None = None  # tests replace the file download

    # ---- listening -------------------------------------------------------------------------------------

    async def run(self) -> None:
        quiet = not get_state(self.conn, OFFSET)  # the first start: what piled up before it is old news
        delay = 5
        async with httpx.AsyncClient(timeout=LONG_POLL + 10) as c:
            while True:
                try:
                    await self.handle(await self.fetch(c, self.offset()), quiet)
                    quiet, delay, self.failing = False, 5, False
                except (notify.Unsent, notify.Refused) as e:
                    self._failed(str(e))
                    delay = 300 if isinstance(e, notify.Refused) else min(delay * 2, 60)
                    await asyncio.sleep(delay)
                except Exception as e:  # one bad message must not stop the listener
                    audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="listen")
                    await asyncio.sleep(60)

    def offset(self) -> int | None:
        stored = get_state(self.conn, OFFSET)
        return int(stored) if stored else None

    async def fetch(self, c: httpx.AsyncClient, offset: int | None) -> list[dict]:
        """New messages. Only plain messages are asked for: an edited message is never a new command."""
        url = notify.method_url(self.s, "getUpdates")
        body: dict = {"timeout": LONG_POLL, "allowed_updates": ["message"]}
        if offset is not None:
            body["offset"] = offset
        try:
            r = await c.post(url, json=body)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise notify.Unsent(type(e).__name__) from None  # str(e) can hold the address and the token
        if r.status_code == 409:  # another program is asking for the same messages: wait it out
            raise notify.Unsent("HTTP 409")
        notify.check(r)
        try:
            result = r.json()["result"]
        except (ValueError, KeyError, TypeError):
            raise notify.Unsent("unreadable answer") from None
        if not isinstance(result, list):
            raise notify.Unsent("unreadable answer")
        return result

    def _failed(self, why: str) -> None:
        if not self.failing:  # one row when it starts failing, not one per try
            audit(self.conn, "core", "telegram.listen", "failed", error=why)
        self.failing = True

    # ---- one batch ---------------------------------------------------------------------------------------

    async def handle(self, updates: list, quiet: bool = False) -> None:
        missed = False
        for u in updates:
            if not isinstance(u, dict) or not isinstance(u.get("update_id"), int):
                continue
            set_state(
                self.conn, OFFSET, str(u["update_id"] + 1)
            )  # before acting: a crash never repeats a text
            m = u.get("message")
            if not self._from_owner(m):
                self._ignore()
                continue
            text = m.get("text")
            if not (isinstance(text, str) and intents.match_reply(text)):
                self.a.note_text(m.get("message_id", 0))  # it closes the question before it
            if not isinstance(m.get("date"), int) or time.time() - m["date"] > STALE:
                missed = True
            else:
                await self._take(m)
        if missed and not quiet:
            await self._say(MISSED)

    def _from_owner(self, m) -> bool:
        if not isinstance(m, dict) or any(k in m for k in FORWARDED):
            return False
        chat, sender = m.get("chat"), m.get("from")
        return (
            isinstance(chat, dict)
            and isinstance(sender, dict)
            and chat.get("type") == "private"
            and chat.get("id") == self.owner
            and sender.get("id") == self.owner
            and sender.get("is_bot") is not True
        )

    def _ignore(self) -> None:
        self.ignored += 1
        if time.monotonic() - self.ignored_at >= IGNORED_EVERY:
            audit(self.conn, "core", "telegram.ignored", "ignored", count=self.ignored)
            self.ignored, self.ignored_at = 0, time.monotonic()

    async def _take(self, m: dict) -> None:
        self.a.phone_again = float("-inf")  # the chat works
        if self.a.phone_trusted():  # here, for what never becomes a turn too, such as "call me"
            self.a.phone_seen = datetime.now().astimezone()
        number = m.get("message_id", 0)
        to = m["reply_to_message"].get("message_id") if isinstance(m.get("reply_to_message"), dict) else None
        text, at = m.get("text"), datetime.fromtimestamp(m["date"]).astimezone()
        if "voice" in m:
            # not awaited: a typed "stop" must be read while the note is being worked on
            self._start(self._turn(self._start(self._hear(m["voice"])), at, number, to))
        elif "document" in m or "photo" in m or "audio" in m:
            await self._take_file(m, at, number)
        elif not isinstance(text, str):
            await self._say(NON_TEXT)
        elif len(text) > MAX_IN:
            await self._say(TOO_LONG)
        elif text.strip().lower().startswith("/start"):
            await self._say(HELLO_TRUSTED if self.a.phone_trusted() else HELLO)
        elif not await self._at_once(text):
            audit(self.conn, "owner", "telegram.turn", "received", chars=len(text))
            self._start(self._turn(text, at, number, to))

    async def _take_file(self, m: dict, at: datetime, number: int) -> None:
        said = m["caption"] if isinstance(m.get("caption"), str) else ""
        if said and await self._at_once(said):
            return
        if not self.a.phone_trusted():
            await self._say(NO_FILES)
            return
        group = f"album {m['media_group_id']}" if m.get("media_group_id") else f"file {number}"
        if group in self.albums:
            self.albums[group].append(m)
            return
        if group in self.closed:
            await self._say(FILE_LATE)
            return
        self.albums[group] = [m]
        # also when a halt ends it before its turn came
        self._start(self._files(group, at)).add_done_callback(lambda _: self.albums.pop(group, None))

    def _start(self, work, halts: bool = True) -> asyncio.Task:
        t = asyncio.create_task(work)
        if halts:  # a halt cancels it
            self.a.track(t)
        self.turns.add(t)
        t.add_done_callback(self.turns.discard)
        return t

    async def _at_once(self, text: str) -> bool:
        """A stop or "call me": done now, never queued behind a brain call."""
        if intents.is_kill(text):
            audit(self.conn, "owner", "telegram.turn", "stop", chars=len(text))
            self.waiting = None
            stopped = self.a.halt()
            await self._say(stopped if self.a.phone_trusted() else STOPPED)
        elif intents.is_call_me(text):  # it asks no brain
            audit(self.conn, "owner", "telegram.turn", "call me", chars=len(text))
            self.a.close_question(texted=True)  # like any other text, it closes the question asked by text
            # not awaited: a "stop" right behind it must not wait for Telegram. Not tracked: a halt leaves it
            t = asyncio.create_task(self._say(self.call(self._say)))
            self.turns.add(t)
            t.add_done_callback(self.turns.discard)
        else:
            return False
        return True

    # ---- a voice note ----------------------------------------------------------------------------------

    async def _hear(self, voice) -> tuple[str, str]:
        """(what was asked, "") or ("", the line to answer with); both empty when it is already dealt with."""
        try:
            over = (("duration", noteproc.MAX_SECONDS), ("file_size", noteproc.MAX_BYTES))
            if any(isinstance(n := voice.get(k), int) and n > most for k, most in over):
                return "", NOTE_TOO_LONG
            folder = self.s.models_dir / callmodels.WHISPER_DIR
            if importlib.util.find_spec("faster_whisper") is None or not callmodels.files_present(
                folder, callmodels.WHISPER_FILES
            ):
                return "", NOTES_NOT_SET_UP
            async with asyncio.timeout(FETCH_SECONDS):
                audio = await self._download(voice["file_id"])
            if audio is None:
                return "", NOTE_TOO_LONG
            async with self.hearing:
                out = await transcribe(folder, audio)
            if "error" in out:
                return "", NOTE_TOO_LONG if out["error"] == "long" else NOTES_NOT_SET_UP
            text = out["text"].strip()
            if not text:
                return "", NOT_UNDERSTOOD
            if len(text) > MAX_IN:
                return "", TOO_LONG
            if await self._at_once(text):
                return "", ""
            audit(self.conn, "owner", "telegram.turn", "received", chars=len(text))
            return text, ""
        except Exception as e:  # only the type: the text of an error can hold the address or what was said
            audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="voice")
            return "", FAILED

    # ---- files for an agent ------------------------------------------------------------------------------

    async def _files(self, group: str, at: datetime) -> None:
        """Files that were sent together: for the agent named with them, or kept until one is named."""
        async with self.lock:  # from the start, so that a text sent right after them comes after them
            if group.startswith("album"):
                await asyncio.sleep(ALBUM_WAIT)
            sent = self.albums.pop(group)
            self.closed.append(group)
            captions = [c for m in sent if isinstance(c := m.get("caption"), str) and c.strip()]
            said = "\n".join(captions)
            named = {agent for c in captions if (agent := agents.meant(c))}
            audit(self.conn, "owner", "telegram.turn", "files", count=len(sent), chars=len(said))
            if is_halted(self.conn):
                await self._say(HALTED)
                return
            try:
                async with asyncio.timeout(FETCH_SECONDS * 2):
                    files = await self._fetch_files(sent)
            except Exception as e:  # only the type: the text of an error can hold the address
                audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="file")
                files = FAILED
            if isinstance(files, str):
                await self._say(files)
            elif len(named) == 1:
                await self._work(named.pop(), files, said, at)
            else:
                before = self.waiting and time.monotonic() <= self.waiting[2]
                until = time.monotonic() + FILE_WAIT
                self.waiting = files, said, until
                later = lambda: self._start(self._forget(until), halts=False)  # noqa: E731
                asyncio.get_running_loop().call_later(FILE_WAIT, later)
                await self._say(f"{FILE_FOR} {FILE_REPLACED}" if before else FILE_FOR)

    async def _forget(self, until: float) -> None:
        """Let go of files that nobody was named for in time, but not of others that came after them, nor
        while a text that came in time still waits for its turn."""
        async with self.lock:
            if self.waiting and self.waiting[2] == until:
                self.waiting = None

    async def _fetch_files(self, sent: list[dict]) -> list[tuple[str, bytes]] | str:
        """(name, bytes) of each, or the line that says why not. All or none: he never works on half."""
        allowed = agents.KINDS + agents.CHAT_LOGS
        found, size = [], 0
        for m in sent:
            photo = m["photo"][-1] if m.get("photo") else None  # the last is the largest
            audio = m.get("audio")
            file = photo or audio or m["document"]
            if photo:
                name = f"photo {m['message_id']}.jpg"
            elif audio:
                name = str(file.get("file_name") or f"recording {m['message_id']}.mp3")
            else:
                name = str(file.get("file_name") or "file")
            if PureWindowsPath(name).suffix.lower() not in allowed:
                return FILE_KIND
            size += file["file_size"] if isinstance(file.get("file_size"), int) else 0
            found.append((name, file["file_id"]))
        if size > MAX_FILE:
            return FILE_TOO_BIG
        files = []
        for name, file_id in found:
            left = MAX_FILE - sum(len(data) for _, data in files)
            if (data := await self._download(file_id, left)) is None:
                return FILE_TOO_BIG
            files.append((name, data))
        return files

    async def _work(
        self, agent: agents.Agent, files: list[tuple[str, bytes]], text: str, at: datetime
    ) -> None:
        no = (
            (is_halted(self.conn) and HALTED)  # halted while they waited
            or (not self.a.phone_trusted() and NO_FILES)  # limited while they came in
            or (hide_keys(text) != text and KEY_SAID)
            or (intents.split_override(text)[0] == "local" and NO_LOCAL)
            or (
                agent.name != "agent-coach"
                and any(PureWindowsPath(n).suffix.lower() in agents.CHAT_LOGS for n, _ in files)
                and "Claude Code chat files (.jsonl) are only for my agent coach."
            )
        )
        if no:  # and they are not kept: the next request would send them
            await self._say(no)
            return
        try:
            folder = self.a.desk.take(agent, files)
        except OSError:
            await self._say(FILE_UNSAVED)
            return
        await self._reply(text, at, (agent, folder))

    async def _download(self, file_id: str, most: int = noteproc.MAX_BYTES) -> bytes | None:
        """The file's bytes, or None when more than the limit arrives. Both addresses hold the bot token, so
        an error carries only its type (see core/notify.py)."""
        url = notify.method_url(self.s, "getFile")
        try:
            async with httpx.AsyncClient(timeout=30, transport=self.transport) as c:
                r = await c.post(url, json={"file_id": file_id})
                notify.check(r)
                result = r.json()["result"]
                if isinstance(size := result.get("file_size"), int) and size > most:
                    return None
                path = result["file_path"]
                if not isinstance(path, str) or len(path) > 200 or not FILE_PATH.fullmatch(path):
                    raise notify.Unsent("unreadable answer")
                base = self.s.ahmad_telegram_url.rstrip("/")
                data = bytearray()
                async with c.stream("GET", f"{base}/file/bot{notify.token_of(self.s)}/{path}") as r:
                    notify.check(r)
                    async for chunk in r.aiter_bytes():
                        data += chunk
                        if len(data) > most:
                            return None
                return bytes(data)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise notify.Unsent(type(e).__name__) from None

    # ---- one turn ----------------------------------------------------------------------------------------

    async def _turn(
        self, asked: str | asyncio.Task, at: datetime, number: int = 0, to: int | None = None
    ) -> None:
        """One request, typed (its text) or spoken (the _hear task that is working it out), sent at `at` as
        Telegram message `number`, perhaps as a reply `to` another."""
        came = time.monotonic()  # it can wait long for its turn
        async with self.lock:
            text = asked
            if isinstance(asked, asyncio.Task):
                # shield: a spoken "stop" halts from inside that task, and this cancel must not reach it
                text, reply = await asyncio.shield(asked)
                if reply:
                    await self._say(reply)
                if not text:
                    return
            if self.a.phone_trusted() and not await self._place(text, number, to):
                return
            if self.waiting and came > self.waiting[2]:
                self.waiting = None
            if self.waiting and self.a.phone_trusted() and (agent := agents.meant(text)):
                (files, said, _), self.waiting = self.waiting, None
                await self._work(agent, files, f"{said}\n{text}".strip(), at)
            else:
                await self._reply(text, at)

    async def _reply(self, text: str, at: datetime, job: tuple[agents.Agent, Path] | None = None) -> None:
        """Have it answered, and send the answer where it may go. `job`: it came with files for an agent."""
        trace: dict = {}
        lines: list[str] = []
        try:
            async for line in self.a.hear(text, verified=False, trace=trace, texted=True, at=at, job=job):
                if line:
                    lines.append(line)
        except Exception as e:  # like respond() in server.py: one bad request must not stop the service
            audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="text")
            await self._say(FAILED)
            return
        if not lines:
            return
        if self.a.phone_trusted():
            text = "\n".join(lines)
            if piece := trace.get("piece"):  # what an agent wrote: a file when one message cannot hold it
                whole = f"{text}\n\n{piece}"
                # the file goes first, so that a yes still answers the question in the text after it
                if len(whole) <= notify.MAX_TEXT or not await self.a.text_piece(piece):
                    text = whole
                if not self.a.phone_trusted():  # limited while the file was on its way
                    self.hold(notify.PhoneOnly(whole))
                    return
            await self._answer(text, self.a.open_texted)
        elif trace.get("private") is False or all(line in FIXED for line in lines):
            if self.a.open_texted and not any(line in FIXED for line in lines):
                lines.append(ASK_THERE)
            await self._say("\n".join(FIXED.get(line, line) for line in lines))
        else:  # private, or a path that never said it was clear: it stays on the laptop
            if self.a.open_texted:
                lines.append(ASK_THERE)
            self.hold("Answer to your text: " + "\n".join(lines))
            if piece := trace.get("piece"):  # limited while an agent worked. It is not for saying aloud
                self.hold(notify.PhoneOnly(piece))
            await self._say(WAITING)

    async def _place(self, text: str, number: int, to: int | None = None) -> bool:
        """Open the question that this text answers. False when it was a yes or no that cannot count: the
        question is then put again."""
        if not intents.match_reply(text):
            return True
        async with self.a.sending:  # an alert that is just going out may be what it answers
            pass
        if not self.a.phone_trusted():  # limited while this waited: it answers nothing that was asked before
            self.a.open_texted = None
            return True
        question, sure = self.a.question_for(number, to)
        if question is None or (sure and self.a.still_open(question)):
            self.a.open_texted = question
            return True
        line = UNSURE
        if not self.a.still_open(question):
            line, question = ANSWERED, self.a.question_for(float("inf"))[0]
        if question and self.a.still_open(question):
            line = f"{line} {self.a.put(question)}"
        else:
            question = None
        await self._answer(line, question)
        return False

    async def _answer(self, text: str, question: tuple[str, int | str] | None) -> None:
        """Send a whole answer to a trusted phone. The `question` in it is open only once it got there, and
        what did not get there is kept."""
        try:
            sent = await notify.send_all(self.s, text)
        except (notify.Unsent, notify.Refused) as e:
            self._unsent(e)
            self.a.note_text(None, question)
            self.a.note_text(None, unasked=True)  # it may have got there, so a yes to it is not sure
            left = f"Answer to your text: {e.rest}" + (
                f"\n{ASK_FIRST}" if question and question[0] == "approval" else ""
            )
            self.hold(notify.PhoneOnly(left))
        else:
            self.a.note_text(sent, question if sent else None)  # without its number, no yes can be placed

    async def _say(self, text: str) -> None:
        try:
            self.a.note_text(await notify.send_all(self.s, text), unasked=True)
        except (notify.Unsent, notify.Refused) as e:
            self._unsent(e)

    def _unsent(self, e: notify.Unsent | notify.Refused) -> None:
        if str(e) != "HTTP 400":  # that is about this one text
            self.a.pause_phone(e)
        audit(self.conn, "core", "message.owner", "failed", 1, via="telegram", error=str(e))


def _note_command(folder: Path) -> list[str]:
    # -P: without it Python looks for modules in the working folder, which the owner can write to
    return [sys.executable, "-P", "-X", "utf8", "-m", "ahmad.core.noteproc", str(folder)]


async def transcribe(folder: Path, audio: bytes) -> dict:
    """noteproc.hear in a child of its own, so core never loads a speech library. The child gets the call
    child's scrubbed environment; it is killed when it takes too long or a halt cancels this."""
    from ahmad.core import callctl  # callctl imports this module

    proc = await asyncio.create_subprocess_exec(
        *_note_command(folder),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,  # it could hold anything
        env=callctl.child_env(),
        cwd=folder,
        creationflags=subprocess.CREATE_NO_WINDOW,  # core has no console; don't flash one up
    )
    try:
        async with asyncio.timeout(NOTE_SECONDS):
            out, _ = await proc.communicate(audio)
    finally:
        if proc.returncode is None:
            proc.kill()
    if proc.returncode:
        raise RuntimeError("the voice note child failed")
    return json.loads(out.splitlines()[-1])
