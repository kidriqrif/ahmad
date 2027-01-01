r"""`ahmad run`: the core service. JSON lines over the named pipe \\.\pipe\ahmad-core.

Frontend -> core:  {"type": "hear", "id": 1, "text": "what time is it"}
Core -> frontend:  {"type": "say", "id": 1, "text": "It's 9 p.m."} ... then {"type": "done", "id": 1}
Frontend -> core:  {"type": "hello", "alerts": true}   (subscribe to unprompted speech: reminders)
                     {"type": "input", "tick": 81234}   (win32.last_input() of the owner's desktop)
Core -> frontend:  {"type": "say", "id": null, "text": "Reminder: ...", "alert": true}   (subscribers only)
Core -> frontend:  {"type": "show", "what": "dashboard"}   (subscribers only: a page of intents.PAGES)

Only the owner's account may talk: the pipe's permissions keep others out, and core asks Windows who is on
the other end, which also turns away the core account itself. A hotkey press is physical presence, so a
turn from the owner counts as a verified speaker unless the frontend says otherwise: it sends
"verified": false for turns heard without a key press (the follow-up window), which can never loosen
anything.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from ahmad import agents, intents, laptop, nudges, outreach, schedules
from ahmad.assistant import Assistant, opening
from ahmad.computer import HALTED
from ahmad.core import (
    callctl,
    callproto,
    dash,
    freebusy,
    notify,
    pipes,
    ringer,
    videos,
    win32,
    youtube,
)
from ahmad.core.config import Settings
from ahmad.core.store import audit, get_state, is_halted, is_paused, now, open_store, set_state, turns
from ahmad.policy import Action
from ahmad.skills import NO_REASON, spoken_when
from ahmad.texting import CALL_FAILED, CALLING, CANT_CALL, FIXED, ON_A_CALL, Say, Texting

MAX_LINE = 64 * 1024
LATE = timedelta(minutes=2)
CALL_LATE = timedelta(minutes=15)  # later than this, a call set for a time is not made
CAROUSELL_EVERY = 60  # seconds between checks for something new there
UNTEXTED = "phone.untexted"  # yet to go to the phone, oldest first: [[when, text, for it alone or UNSAID]]
UNTEXTED_MAX = 50
UNSENT = "There's an answer that I couldn't text you. Press the key and ask me again."
UNSAID = "unsaid"  # marks the rest of a text that was cut off
REST = "The rest of what I texted you: "
ASK_AGAIN = "Ask for it if you still need it."
AGENT_BROKE = f"Something went wrong, so it didn't finish. {ASK_AGAIN}"
TELL_AGAIN = (60, 600)  # seconds before the text about a missed call is tried again
ALERT_EVERY = timedelta(minutes=10)  # an unanswered urgent approval is alerted again
ALERT_MAX = 12  # two hours of that, then it stops; the approval still waits at the laptop
RING_MAX = 3  # a repeat alert (never the first) also rings the phone, this many times for each approval
# seconds after a start before Ahmad waits for calls: a child of a core that crashed is gone by then (it has
# callproto.EXIT_GRACE_SECONDS), and only one process may use the ringer session
ANSWER_FIRST = 15
ANSWER_PAUSE = 3  # seconds before Ahmad waits for the next call from the owner ...
ANSWER_IDLE = 15  # ... and before it looks again when it is halted, or calls cannot work
ANSWER_RETRY = 60  # ... and after a wait that broke off by itself, such as a lost connection
RING_TIMEOUT = 90  # seconds; a call hangs up in about 30, this stops a stuck one from holding the loop
AT_LAPTOP = timedelta(minutes=3)  # used this recently, the laptop is where the owner is
AWAY_AFTER = timedelta(minutes=3)  # an approval nobody answered at the laptop for this long goes to the phone
CALENDAR_TIMEOUT = 20  # seconds to learn whether the owner is busy; a stuck answer must not hold the loop
SHOW_WAIT = 2  # seconds a window gets to take a "show" line before it is skipped


class Tried(NamedTuple):
    """How one try to text the owner went."""

    rest: str  # what did not get through
    some: bool  # whether anything did
    bad: bool = False  # Telegram takes no such text, now or later


class Server:
    def __init__(
        self,
        s: Settings,
        conn: sqlite3.Connection,
        assistant: Assistant | None = None,
        owner_sid: str | None = None,
    ):
        self.s, self.conn = s, conn
        self.a = assistant or Assistant(s, conn)
        self.owner_sid = owner_sid or win32.account_sid(s.ahmad_owner)
        if self.owner_sid is None:
            raise ValueError(f"AHMAD_OWNER {s.ahmad_owner!r} is not a user on this computer")
        self.clients: set[asyncio.StreamWriter] = set()  # subscribed to alerts
        self.pending: set[asyncio.Task] = set()  # done messages still being sent
        self.listening: asyncio.Task | None = None  # waits for the owner to call Ahmad
        self.on_call = False  # the owner called, and that call is not over
        self.calling = False  # Ahmad is calling the owner
        self.not_taking: str | None = None  # why the last wait for a call broke off
        self.owner_seen: datetime | None = None  # the last turn that came from the owner at the laptop
        self.used: datetime | None = None  # when the laptop was last used, or spoken to
        self.phone_failing = False  # whether the last text did not get through
        # agents to try again: how often they were tried, when last, and for which schedule
        self.again: dict[str, tuple[int, datetime, tuple]] = {}
        self.a.show = self.show_all
        self.started = datetime.now(UTC)  # shown as uptime in the dashboard snapshot

    async def start(self) -> pipes.Listener:
        return await pipes.serve(self.s.ahmad_pipe, self.on_client, allow=self.owner_sid, limit=MAX_LINE)

    def is_owner(self, writer: asyncio.StreamWriter) -> bool:
        sid = pipes.peer_sid(writer)
        if sid != self.owner_sid:
            audit(self.conn, "core", "ipc.connect", "refused", sid=sid)
        return sid == self.owner_sid

    async def on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        checked = False
        try:
            while line := await reader.readline():
                if not checked:  # Windows can only name a client once something has been read from it
                    if not self.is_owner(writer):
                        break
                    checked = True
                try:
                    msg = json.loads(line)
                    if msg.get("type") == "hello" and msg.get("alerts") is True:
                        self.clients.add(writer)
                        continue
                    if msg.get("type") == "input":
                        self.touched(int(msg["tick"]))
                        continue
                    if msg.get("type") == "dash":  # read-only and polled often, so it is never audited
                        try:
                            data = dash.snapshot(self.conn, self.s, self.started)
                            data["core"]["working"] = self.a.computer.busy
                        except Exception:  # the window shows "not available"; the connection carries on
                            data = None
                        await self.send(writer, {"type": "dash", "id": msg.get("id"), "data": data})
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
                # the frontend can only lower it; while Ahmad is working the laptop, what arrives may be its
                # own typing or clicking, so nothing counts as the owner then
                verified = msg.get("verified") is not False and not self.a.computer.busy
                if not self.a.computer.busy:
                    self.touched(win32.ticks())
                if verified:
                    self.owner_seen = datetime.now().astimezone()
                if page := intents.page_asked(
                    text
                ):  # handled inline too; it works while halted, it only displays
                    await self.show_page(writer, mid, verified, page)
                    continue
                task = asyncio.create_task(self.respond(writer, mid, text, verified))
                # done comes only from here, once, whether the request finished, failed or was cancelled
                task.add_done_callback(lambda t, mid=mid: self._send_done(writer, mid))
                self.a.track(task)
        except (OSError, asyncio.LimitOverrunError, ValueError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()

    def _start(self, work: Coroutine) -> asyncio.Task:
        """Run it on its own. asyncio holds tasks only weakly, so `pending` keeps it until it is done."""
        t = asyncio.create_task(work)
        self.pending.add(t)
        t.add_done_callback(self.pending.discard)
        return t

    async def show_page(self, writer: asyncio.StreamWriter, mid, verified: bool, page: str) -> None:
        """Open a page in every window, the one that asked included. Display only, like the dash
        message: no audit row, and the phrase is never logged. Only a verified speaker gets it. It is not an
        answer, so it closes any open question first, whether the speaker is verified or not."""
        # A line read just before this one has a task that has not started: one turn of the loop lets it meet
        # the open question first, so a "yes" sent right before "show the dashboard" still answers it.
        await asyncio.sleep(0)
        self.a.close_question()
        if verified:
            self.show_all(page)
            text = opening(page)
        else:
            text = "I can only show that to you, and I could not confirm it is you."
        await self.send(writer, {"type": "say", "id": mid, "text": text})
        await self.send(writer, {"type": "done", "id": mid})

    def show_all(self, page: str) -> bool:
        """Open a page in every window. False when there is none."""
        for w in list(self.clients):
            self._start(self._show(w, {"type": "show", "what": page}))
        return bool(self.clients)

    async def _show(self, writer: asyncio.StreamWriter, msg: dict) -> None:
        """Send one line, giving up on a window that does not take it within SHOW_WAIT seconds."""
        try:
            await asyncio.wait_for(self.send(writer, msg), SHOW_WAIT)
        except (TimeoutError, OSError):
            pass  # only for display; the next one tries again

    async def respond(self, writer: asyncio.StreamWriter, mid, text: str, verified: bool = True) -> None:
        try:
            async for line in self.a.hear(text, verified=verified):
                if line:
                    await self.send(writer, {"type": "say", "id": mid, "text": line})
        except Exception as e:  # one bad request must not take the service down
            audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="answer")
            await self.send(writer, {"type": "say", "id": mid, "text": callctl.WENT_WRONG})

    def _send_done(self, writer: asyncio.StreamWriter, mid) -> None:
        self._start(self.send(writer, {"type": "done", "id": mid}))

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

    def touched(self, tick: int) -> None:
        """The laptop was used at `tick`, of which Windows keeps 32 bits. What Ahmad typed and clicked himself
        does not count: Windows' own count tells the two apart to the millisecond, however late this comes."""
        t, count = datetime.now().astimezone(), win32.ticks()
        ago = (count - tick) & 0xFFFFFFFF
        at = t - timedelta(milliseconds=ago)
        if self.used and self.used > t:  # the clock was set back, here and below
            self.used = None
        if self.a.phone_seen and self.a.phone_seen > t:
            self.a.phone_seen = None
        if not self.a.computer.pressing and count - ago > self.a.computer.ended:
            self.used = max(at, self.used or at)

    def here(self) -> bool:
        """The owner is at the laptop: they used it a moment ago, and have not texted or called since. What is
        said unasked goes to one place only, there or the phone (owner, 2026-12-31)."""
        if not self.clients or self.used is None:
            return False
        if not timedelta(0) <= datetime.now().astimezone() - self.used <= AT_LAPTOP:
            return False
        return self.a.phone_seen is None or self.used > self.a.phone_seen

    def for_phone(self, approval: int) -> bool:
        """Not while the owner is at the laptop, where it was put to them. One that came by text, or from a
        program, was not."""
        return not (approval in self.a.asked_here and self.here())

    def _texts(self) -> bool:
        """Whether what is said unasked may be texted."""
        return notify.configured(self.s) and self.a.phone_trusted()

    def _phone(self) -> bool:
        """The same, and Telegram may be tried now."""
        return self._texts() and time.monotonic() >= self.a.phone_again

    async def _text(self, text: str, wanted: Callable[[], bool] = lambda: True) -> Tried:
        """Text the owner something unasked."""
        async with self.a.sending:
            # looked at again: it can have waited for an alert that a halt then cancelled
            if is_halted(self.conn) or not self._phone() or not wanted():
                return Tried(text, False)
            try:
                sent = await notify.send_all(self.s, text)
            except (notify.Unsent, notify.Refused) as e:
                self.a.pause_phone(e)
                if not self.phone_failing:  # one row when it starts failing, not one per try
                    audit(self.conn, "core", "message.owner", "failed", 1, via="telegram", error=str(e))
                self.phone_failing = True
                self.a.note_text(None, unasked=True)  # it may have got there all the same
                return Tried(e.rest, e.some, str(e) == "HTTP 400")
            self.phone_failing = False
            self.a.note_text(sent, unasked=True)
            return Tried("", True)

    def _untexted(self) -> list[list]:
        # a row of two fields is from an older version
        return [[*row, False][:3] for row in json.loads(get_state(self.conn, UNTEXTED) or "[]")]

    def text_later(self, text: str, unsaid: bool = False) -> None:
        """`unsaid`: the rest of a text that was cut off, which the laptop did not say."""
        kept = [*self._untexted(), [now(), text, UNSAID if unsaid else isinstance(text, notify.PhoneOnly)]]
        set_state(self.conn, UNTEXTED, json.dumps(kept[-UNTEXTED_MAX:]))
        self._not_texted(kept[:-UNTEXTED_MAX])

    def _not_texted(self, rows: list[list]) -> None:
        """These will not reach the phone: the laptop says what it has not said yet."""
        lines = [f"{REST}{text}" if kind == UNSAID else UNSENT for _, text, kind in rows if kind]
        for line in dict.fromkeys(lines):
            self.hold(line)

    async def text_kept(self) -> None:
        """Text what waits for the phone, oldest first. Once the phone is limited nothing may go there."""
        if not self._texts():
            if kept := self._untexted():
                self._not_texted(kept)
                set_state(self.conn, UNTEXTED, "[]")
            return
        while self._phone() and not is_halted(self.conn) and (kept := self._untexted()):
            first = at, text, kind = kept[0]
            said = datetime.fromisoformat(at)
            late = datetime.now(UTC) - said > LATE
            from_then = f"This was for you {spoken_when(said.astimezone())}: " if late else ""
            tried = await self._text(from_then + text)
            left, bad = tried.rest.removeprefix(from_then), tried.bad
            if bad:  # this message, not the chat: it must not hold up all the others
                self.a.phone_again = float("-inf")
            kept = self._untexted()  # more can have come meanwhile
            if first in kept:
                i = kept.index(first)
                kept[i : i + 1] = [[at, left, kind]] if left and not bad else []
                set_state(self.conn, UNTEXTED, json.dumps(kept))
            if bad:
                self._not_texted([[at, left, kind]])

    async def deliver_due(self) -> int:
        """Speak due reminders, or text them when the owner is not at the laptop. Held while halted, or while
        there is neither a frontend that has subscribed to alerts nor such a phone."""
        if not (self.clients or self._phone()) or is_halted(self.conn):
            return 0
        rows = self.conn.execute(
            "SELECT * FROM reminders WHERE delivered IS NULL AND cancelled IS NULL AND call=0 AND due <= ?"
            " ORDER BY due",
            (now(),),
        ).fetchall()
        sent = 0
        for r in rows:
            r = _latest(r)
            text = r["text"]
            if datetime.now(UTC) - datetime.fromisoformat(r["due"]) > LATE:
                text = f"I missed this one earlier. {text}"
            took, left = False, ""

            def due(r=r) -> bool:
                return bool(
                    self.conn.execute(
                        "SELECT 1 FROM reminders WHERE id=? AND due=? AND delivered IS NULL"
                        " AND cancelled IS NULL",
                        (
                            r["id"],
                            r["was"],
                        ),  # cancelled and brought back meanwhile: a repeat is due later now
                    ).fetchone()
                )

            # None: the phone. When it cannot be reached now, the laptop says it, and the text goes later:
            # better twice than never
            away, said = not self.here(), False
            for w in [*([None] if away and self._phone() else []), *self.clients]:
                if is_halted(self.conn):
                    if took:  # one window has said it: that one is settled
                        break
                    return sent  # whatever is left stays due for after the resume
                # sending can wait on a slow frontend, so check again before each one
                if not due():
                    break
                if w:
                    said = True
                    took |= await self.send(w, {"type": "say", "id": None, "text": text, "alert": True})
                    continue
                left, took, _ = await self._text(text, lambda: due() and not self.here())
                if took:
                    break
                if self.here():  # they came back while this waited: said there, and no text later
                    away, left = False, ""
            if took:  # if nobody took it, it stays due for the next frontend that subscribes, or the phone
                self._settled(i := self._this_time(r))
                if later := left or (text if said and away and self._texts() else ""):
                    self.text_later(later, unsaid=not said)
                audit(self.conn, "core", "message.owner", "delivered", 1, reminder=i)
                sent += 1
        return sent

    def ring_due(self) -> None:
        """Ring the owner for each call he set for now, with no window or voice program needed. It is marked
        as ringing (call=2) before anything is tried, so that a crash cannot ring over and over; what a crash
        left ringing is kept for the laptop by recover_calls."""
        if is_halted(self.conn):
            return
        busy = self.on_call or self.calling
        for r in self.conn.execute(
            "SELECT * FROM reminders WHERE delivered IS NULL AND cancelled IS NULL AND call=1 AND due <= ?"
            " ORDER BY due",
            (now(),),
        ).fetchall():
            r = _latest(r)
            due = datetime.fromisoformat(r["due"]).astimezone()
            late = datetime.now(UTC) - due > CALL_LATE
            if busy and not late:
                continue  # it rings when the call going on now is over
            r["id"] = self._this_time(r, call=2)
            self.conn.execute("UPDATE reminders SET call=2 WHERE id=?", (r["id"],))
            audit(self.conn, "core", "message.owner", "call due", 1, reminder=r["id"])
            reason, missed = _missed(r)
            # the text goes through Telegram, so the reason stays out: no word list knows every private one
            text = f"I tried to call you {spoken_when(due)}".rstrip(".") + ". It's on your laptop."
            if late:
                self.hold(missed.replace("I tried to call you", "I missed calling you"))
                self._settled(r["id"])
            elif not callctl.can_answer(self.s):
                self._not_rung(missed, text)
                self._settled(r["id"])
            else:
                self.calling = busy = True
                begun: list[bool] = []

                def over(_task, i=r["id"], missed=missed, begun=begun) -> None:
                    self.calling = False
                    if not begun:  # a halt came before the task took its first step
                        self.hold(missed)
                    self._settled(i)

                why = (f"Hey, it's Ahmad, calling {reason}.", missed)
                task = asyncio.create_task(self._ring_at_time(why, text, begun))
                task.add_done_callback(over)
                self.a.track(task)  # a halt hangs up

    def _this_time(self, r: dict, call: int = 0) -> int:
        """The row to mark for this one time. A repeat moves on to its next time and leaves a row that comes
        once for this one, so its own id stays good for a cancel or "undo that"."""
        if not r["repeat"]:
            return r["id"]
        due = datetime.fromisoformat(r["due"])
        following = turns(due, r["repeat"], due)[1]  # not from now: one may have come due while this was said
        # both or neither: else a crash could say it twice, or never again
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            i = self.conn.execute(
                "INSERT INTO reminders(due, text, created, call, delivered) VALUES (?,?,?,?,?)",
                (r["due"], r["text"], r["created"], call, None if call else now()),  # a call has yet to ring
            ).lastrowid
            self.conn.execute(
                "UPDATE reminders SET due=? WHERE id=? AND due=?",  # not if it was brought back meanwhile
                (following.isoformat(timespec="seconds"), r["id"], r["was"]),
            )
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        return i

    def _settled(self, i: int) -> None:
        self.conn.execute("UPDATE reminders SET delivered=? WHERE id=?", (now(), i))

    def recover_calls(self) -> None:
        """Core ended while these were ringing: nobody knows if they were heard, so the laptop says it."""
        for r in self.conn.execute(
            "SELECT * FROM reminders WHERE call=2 AND delivered IS NULL AND cancelled IS NULL"
        ).fetchall():
            self.hold(_missed(r)[1])
            self._settled(r["id"])

    def _not_rung(self, missed: str, text: str) -> None:
        self.hold(missed)
        self._tell(text)

    def _tell(self, text: str) -> None:
        async def send() -> None:
            for pause in (*TELL_AGAIN, None):  # no internet is a likely reason that the call failed too
                if is_halted(self.conn):  # the laptop has the line
                    return
                try:
                    await notify.send(self.s, text)
                    return
                except (notify.Unsent, notify.Refused) as e:
                    audit(self.conn, "core", "message.owner", "failed", 1, via="telegram", error=str(e))
                    if pause is None or isinstance(e, notify.Refused):
                        return
                await asyncio.sleep(pause)

        # a trusted phone gets the line itself, like all that is held (deliver_due)
        if notify.configured(self.s) and not self.a.phone_trusted():
            self._start(send())  # not awaited: a slow text must not count as a call still going on

    async def _ring_at_time(self, why: tuple[str, str], text: str, begun: list[bool]) -> None:
        begun.append(True)
        try:
            await self.stop_listening()
        except asyncio.CancelledError:  # halted before the phone was asked to ring
            self.hold(why[1])
            raise
        if self.on_call:  # the owner called first
            self._not_rung(why[1], text)
            return
        kept: list[str] = []

        def hold(line: str) -> None:
            kept.append(line)
            self.hold(line)

        try:
            # the call itself holds `why` for the laptop when it is not heard
            out = await callctl.place(
                self.s, self.conn, self.a, approvals=[], urgent=False, hold=hold, why=why
            )
            stuck = out.reason == "max_time" and not out.exchanges
            if out.connected and out.reason in callctl.ENDED_WELL and not stuck:
                return
        except ringer.RingFailed as e:  # a fixed short reason, never server text
            audit(self.conn, "core", "message.owner", "ring failed", 1, error=str(e))
        except Exception as e:
            audit(self.conn, "core", "message.owner", "ring failed", 1, error=type(e).__name__)
        if why[1] not in kept:  # it broke off after he heard why: still kept, as the text says
            self.hold(why[1])
        self._tell(text)

    async def send_alerts(self, wait: bool = True) -> int:
        """Alert the owner's phone about approvals nobody has answered: the urgent ones at once, any other one
        once it has waited AWAY_AFTER at the laptop. One alert covers all of them, again every ALERT_EVERY, at
        most ALERT_MAX times each. Held while halted, and while the
        owner is at the laptop, where the question was put. A failed try counts, so a dead network cannot
        fill the audit log. `wait`: return only when the call this places is over."""
        if not notify.configured(self.s) or is_halted(self.conn):
            return 0
        rows = self.conn.execute(
            "SELECT id, alerts, rings, urgent FROM approvals WHERE (urgent=1 OR created <= ?)"
            " AND decided IS NULL AND expires > ? AND alerts < ? AND (alerted IS NULL OR alerted <= ?)"
            " AND kind != 'organise.video'"  # an idea he suggested: nothing waits for the answer
            " ORDER BY id",
            (now(-AWAY_AFTER), now(), ALERT_MAX, now(-ALERT_EVERY)),
        ).fetchall()
        rows = [r for r in rows if self.for_phone(r["id"])]
        if not rows:
            return 0
        ids = [r["id"] for r in rows]

        async def alert() -> bool:
            async with self.a.sending:
                # only now: one can be answered, or the phone limited, while this waited
                waiting = self.a.gate.waiting()
                if not (left := [i for i in ids if i in waiting and self.for_phone(i)]):
                    return False
                ids[:], rows[:] = left, [r for r in rows if r["id"] in left]  # the others count no try
                about = {"about": self.a.gate.ask(left[0], call=True)} if self.a.phone_trusted() else {}
                sent = None
                try:
                    sent = await notify.push(self.s, urgent=any(r["urgent"] for r in rows), **about)
                finally:
                    if about:
                        self.a.note_text(sent, ("approval", left[0]), unasked=True)
                        if not sent:  # it may not have got there, so a yes to it is not sure
                            self.a.note_text(None, unasked=True)
                return True

        push = asyncio.ensure_future(alert())
        self.a.track(push)  # a halt cancels an alert that has not gone out yet
        refused = gone = False
        try:
            if not await push:
                return 0
            audit(self.conn, "core", "message.owner", "alerted", 1, approvals=ids)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise  # core is shutting down
            return 0  # halted: nothing is marked, so the alert goes out after the owner resumes
        except notify.Unsent as e:
            audit(self.conn, "core", "message.owner", "failed", 1, approvals=ids, error=str(e))
        except notify.Refused as e:
            audit(self.conn, "core", "message.owner", "refused", 1, approvals=ids, error=str(e))
            refused = True
            if not ringer.configured(self.s):  # no call can follow, and the text will not work later either
                gone = True
        for r in rows:
            i, n = r["id"], ALERT_MAX if gone else r["alerts"] + 1
            self.conn.execute("UPDATE approvals SET alerts=?, alerted=? WHERE id=?", (n, now(), i))
        # an urgent approval rings from its first repeat on, any other one with its first alert (it has
        # already waited AWAY_AFTER); the text above never waits for the call
        # with no text getting through, the call is all there is
        # a regular run that needs a yes is not worth a call: nobody asked for it just now
        ring = [r for r in rows if (r["alerts"] >= 1 or not r["urgent"] or refused) and r["rings"] < RING_MAX]
        ring = [r for r in ring if r["id"] not in schedules.waiting(self.conn)]
        if ring and ringer.configured(self.s):
            call = self._start(self.ring_owner([r["id"] for r in ring]))
            if wait:
                await call
        return len(ids)

    async def ring_owner(self, ids: list[int]) -> None:
        """Ring the owner's phone once for these approvals. Their counts are saved before the call, so a crash
        or a halt in the middle cannot make it ring again and again. Nothing here may reach the alert loop."""

        def waiting() -> list[int]:
            return [
                i
                for i in ids
                if self.for_phone(i)
                and self.conn.execute(
                    "SELECT 1 FROM approvals WHERE id=? AND decided IS NULL AND expires > ?", (i, now())
                ).fetchone()
            ]

        # `ring.last` is written a little after the alert that the next round is timed from: wait those
        # seconds out, or that round would lose its ring
        while last := get_state(self.conn, "ring.last"):
            left = (datetime.fromisoformat(last) + ALERT_EVERY - datetime.now(UTC)).total_seconds()
            if not 0 < left <= 60:
                break
            await asyncio.sleep(left)  # again if it wakes a moment too early, as it can on Windows
        # the text push can take a while: ring only for approvals still waiting now, and not while halted;
        # one ring in any ALERT_EVERY for the whole phone, and a skipped ring uses up no approval's ring count
        since = now(-ALERT_EVERY)
        if not waiting() or is_halted(self.conn) or get_state(self.conn, "ring.last") > since:
            return
        if self.on_call or self.calling or not await self.owner_is_free(waiting()):
            return
        await self.stop_listening()
        # the calendar can take a while too, and the owner may have called meanwhile
        if self.on_call or self.calling or not (ids := waiting()) or is_halted(self.conn):
            return
        set_state(self.conn, "ring.last", now())
        for i in ids:
            self.conn.execute("UPDATE approvals SET rings=rings+1 WHERE id=?", (i,))
        two_way = callctl.usable(self.s)
        if not two_way and callctl.enabled(self.s):  # switched on but not working: the plain ring, and why
            audit(
                self.conn,
                "core",
                "message.owner",
                "call unavailable",
                1,
                reason=callctl.unavailable_reason(self.s),
            )
        if two_way:
            urgent = any(
                self.conn.execute("SELECT urgent FROM approvals WHERE id=?", (i,)).fetchone()["urgent"]
                for i in ids
            )
            # made by ensure_future and tracked below: a halt cancels the call, and the turn it is running
            call = asyncio.ensure_future(
                callctl.place(self.s, self.conn, self.a, approvals=ids, urgent=urgent, hold=self.hold)
            )
            wait = callproto.HARD_LIMIT_SECONDS + callproto.EXIT_GRACE_SECONDS + 5
        else:
            call = asyncio.ensure_future(ringer.ring(self.s))
            wait = RING_TIMEOUT
        self.a.track(call)  # a halt hangs up
        self.calling = True
        try:
            await asyncio.wait_for(call, wait)
            audit(self.conn, "core", "message.owner", "rang", 1, approvals=ids)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise  # core is shutting down
        except ringer.RingFailed as e:  # a fixed short reason, never server text
            audit(self.conn, "core", "message.owner", "ring failed", 1, approvals=ids, error=str(e))
        except Exception as e:  # the text alert has gone out; a ring problem must not reach the loop
            audit(self.conn, "core", "message.owner", "ring failed", 1, approvals=ids, error=type(e).__name__)
        finally:
            self.calling = False

    async def stop_listening(self) -> None:
        """The wait for the owner's call holds the ringer session, which only one may use: end it before
        calling. A call that is already up is left alone."""
        if self.listening and not self.on_call:
            self.listening.cancel()
            await asyncio.wait({self.listening})

    def call_me(self, say: Say) -> str:
        """The owner texted "call me": start the call and return the answer to that text. The calendar and the
        ring caps are for calls nobody asked for. `say` texts the owner if the call fails."""
        if is_halted(self.conn):
            return HALTED if self.a.phone_trusted() else FIXED[HALTED]
        if self.on_call or self.calling:
            return ON_A_CALL
        if not callctl.can_answer(self.s):  # the pause after failed calls does not hold for a call asked for
            return CANT_CALL
        self.calling = True
        task = asyncio.create_task(self._call_owner(say))
        task.add_done_callback(self._called)  # not a finally: a halt may cancel the task before it starts
        self.a.track(task)  # a halt hangs up
        return CALLING

    def _called(self, _task: asyncio.Task) -> None:
        self.calling = False

    async def _call_owner(self, say: Say) -> None:
        await self.stop_listening()
        if self.on_call:  # the owner called first
            return
        try:
            out = await callctl.place(self.s, self.conn, self.a, approvals=[], urgent=False, hold=self.hold)
            # a call where nobody speaks ends as "silence", long before its time is up
            stuck = out.reason == "max_time" and not out.exchanges
            if out.reason in callctl.ENDED_WELL and not stuck:  # not picking up is no failure
                return
        except ringer.RingFailed as e:  # a fixed short reason, never server text
            audit(self.conn, "core", "message.owner", "ring failed", 1, error=str(e))
        except Exception as e:
            audit(self.conn, "core", "message.owner", "ring failed", 1, error=type(e).__name__)
        self._start(say(CALL_FAILED))  # not awaited: a slow text must not count as a call still going on

    async def owner_is_free(self, ids: list[int]) -> bool:
        """False, with the reason audited, when the calendar says the owner is busy or cannot be read: the
        text alert has gone out, and the phone does not ring. With no calendar settings at all the owner
        counts as free; with only some of them the calendar cannot be asked, so that holds the ring too. A
        skipped ring is stamped like a ring, so the calendar is asked once in any ALERT_EVERY, and it uses up
        none of the approvals' ring counts."""
        reason = (
            "the calendar settings are incomplete"  # some but not all: a half-made setup is not an opt-out
        )
        if freebusy.configured(self.s):
            look = asyncio.ensure_future(asyncio.wait_for(freebusy.busy(self.s), CALENDAR_TIMEOUT))
            self.a.track(look)  # a halt cancels the question
            try:
                busy = await look
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise  # core is shutting down
                return False  # halted
            except freebusy.Unreadable as e:  # a fixed short reason, never server text
                reason = str(e)
            except Exception as e:  # includes a timeout; never str(e), which could hold an address
                reason = f"the calendar failed: {type(e).__name__}"
            else:
                if not busy:
                    return True
                reason = "busy"
        elif not freebusy.partial(self.s):
            return True  # no calendar settings at all
        set_state(self.conn, "ring.last", now())
        audit(self.conn, "core", "message.owner", "ring held", 1, approvals=ids, reason=reason)
        return False

    def hold(self, text: str) -> None:
        """Keep an answer for the laptop: it is spoken and shown there like a reminder, now if a frontend is
        connected, or when one next connects. While the owner is not there a trusted phone gets it instead,
        and a PhoneOnly always."""
        if isinstance(text, notify.PhoneOnly):
            self.text_later(text)
            return
        at = now()  # one reading: dash.py knows a held answer by due == created
        self.conn.execute("INSERT INTO reminders(due, text, created) VALUES (?,?,?)", (at, text, at))

    async def nudge(self, t: datetime | None = None) -> int:
        """Say what is worth saying unasked (nudges.py), kept for the laptop like a reminder. Held while
        halted or while there is no frontend that has subscribed and no phone that is trusted, and nothing is
        noted as said until there is."""
        if not (self.clients or self._phone()) or is_halted(self.conn):
            return 0
        t = t or datetime.now().astimezone()
        seen = max(filter(None, (self.owner_seen, self.a.phone_seen)), default=None)
        said = nudges.warnings(self.conn, laptop.charge(), laptop.free_space(), t)
        for text in said:  # they already noted themselves as said: keep them before anything is awaited
            self.hold(text)
        for part, due, target in (
            ("brief", nudges.brief_due, ""),
            ("checkin", nudges.checkin_due, "evening"),
            ("plan", nudges.plan_due, "laree"),  # last: it asks a model, and raises when none answers
        ):
            if is_halted(self.conn):  # said while the part before was being put together
                break
            if target == "laree" and is_paused(self.conn):  # "I won't do anything on my own"
                continue
            if due(self.conn, t, seen):
                set_state(self.conn, f"{part}.tried", t.isoformat())  # a failure waits before the next try
                if target == "laree":
                    plan = self.a.plan = asyncio.ensure_future(self.a.laree_plan())
                    self.a.track(plan)  # a halt cancels it
                    try:
                        text = await plan
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            raise  # core is shutting down
                        return len(said)
                    if text is None or self.a.plan_unwanted():  # paused or turned off meanwhile
                        continue
                else:
                    text = await self.a.skills.read_brief(Action("read.brief", target=target))
                    if is_halted(self.conn):
                        break
                self.hold(text)  # first: a crash in between says it twice, not never
                set_state(self.conn, f"{part}.last", t.date().isoformat())
                said.append(text)
                audit(self.conn, "core", "message.owner", "delivered", 1, brief=True)
        if alert := await self.a.skills.check_laree_outreach_auto(t):
            self.hold(alert)
            said.append(alert)
            audit(self.conn, "core", "message.owner", "delivered", 1, outreach=True)
        if (
            self.a.skills.outreach_configured()
            and get_state(self.conn, "laree.outreach.off") != "1"
            and not is_halted(self.conn)
            and not is_paused(self.conn)
            and outreach.followup_due(
                get_state(self.conn, "laree.outreach.followup_done") == "1",
                get_state(self.conn, "laree.outreach.followup_tried"),
                t,
            )
        ):
            set_state(self.conn, "laree.outreach.followup_tried", t.isoformat())
            out = await self.a.gate.run(outreach.followup_action(), actor="core")
            if out.status == "ran" and out.text != "No Laree follow-ups needed sending.":
                note = (
                    "The Laree coach follow-up stopped early. Press the key and ask me about coach replies."
                    if "stopped" in out.text.lower()
                    else "I sent the Laree coach follow-up. Press the key and ask me about coach replies."
                )
                self.hold(note)
                said.append(note)
                audit(self.conn, "core", "message.owner", "delivered", 1, outreach=True)
            elif out.status == "needs_approval":
                set_state(self.conn, "laree.outreach.followup_done", "1")
                self.a.asked_here.add(out.approval)
                self.hold(out.text)
                said.append(out.text)
            elif out.status == "failed":
                self.hold(out.text)
                said.append(out.text)
        return len(said)

    async def nudge_loop(self) -> None:
        tidy_at = float("-inf")
        while True:
            await asyncio.sleep(60)
            if time.monotonic() >= tidy_at:
                tidy_at = time.monotonic() + 3600
                try:
                    self.a.desk.tidy()
                except OSError as e:  # one that is open in another program: next time
                    audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="tidy")
            try:
                await self.nudge()
            except Exception as e:
                audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="nudge")
                await asyncio.sleep(60)

    async def run_agents(self, at: datetime | None = None) -> None:
        """Run the agents whose time has come (schedules.py), one after another, and those that got the yes
        they waited for. None while he is stopped or paused: a run that is due waits until the day is over."""
        self.a.gate.waiting()  # closes those that nobody answered in time
        for name in [r["agent"] for r in schedules.rows(self.conn)]:
            if is_halted(self.conn) or is_paused(self.conn):
                return
            lock = self.a.agent_busy[name]
            if not lock.locked():  # else it works for the owner: after that
                async with lock:
                    # again: one of the owner's jobs can have been in line before this
                    if is_halted(self.conn) or is_paused(self.conn):
                        return
                    await self._agents_turn(name, at or datetime.now().astimezone())

    async def _agents_turn(self, name: str, t: datetime) -> None:
        # read only now: the one before took minutes, and the owner can have changed this one meanwhile
        r = next(iter(schedules.rows(self.conn, name)), None)
        if r is None or r["off"]:
            self.again.pop(name, None)
            return
        title, plan = agents.BY_NAME[name].title, (r["days"], r["at"], r["request"])
        if name in self.again and self.again[name][2] != plan:  # the tries of a schedule that is gone
            del self.again[name]
        if name in self.again and self.again[name][1].date() != t.date():
            del self.again[name]
            await self._hand_over(f"Your {title} didn't finish its last run. {ASK_AGAIN}", "")
        due, said_yes = schedules.due(r, t), False
        if due:
            schedules.started(self.conn, name, t)
            self.again.pop(name, None)
            self.a.skills.forget(name)  # a yes that was not used yet was for an earlier day
        if asked := r["waiting"]:
            said_yes = bool(self.a.skills.allowed(name, self.a.gate.kind_of(asked)))
            if not (said_yes or due or schedules.refused(self.conn, r)):
                return
            self.a.gate.drop(asked)  # a yes can have come to the same question asked another way
            if not said_yes:
                schedules.wait(self.conn, name, None)
                self.again.pop(name, None)
        tries, last, _ = self.again.get(name, (0, t, plan))
        if not (due or said_yes or (tries and t >= last + schedules.RETRY)):
            return
        if due:
            if schedules.runs_today(self.conn, t) >= schedules.MAX_RUNS:
                audit(self.conn, "core", "agent.run", "skipped", agent=name)
                self.hold(
                    f"Your agents ran {schedules.MAX_RUNS} times by themselves today, the most I "
                    f"allow, so I skipped your {title}. Ask for it if you want it today."
                )
                return
            audit(self.conn, "core", "agent.run", "scheduled", agent=name)
        await self._run_agent(name, plan, tries + 1, t)

    async def _run_agent(self, name: str, plan: tuple, tries: int, t: datetime) -> None:
        title, asks = agents.BY_NAME[name].title, None
        job = asyncio.ensure_future(self.a.agent_unasked(name, plan[-1]))
        self.a.track(job)  # a halt cancels it
        self.again.pop(name, None)
        try:
            reply, piece, answered = await job
        except agents.Asks as e:  # a rule of the owner's. send_alerts asks a phone
            asks = e.approval
            if tries > 1:  # those that failed before still count after the yes
                self.again[name] = (tries - 1, t, plan)
            if self.here() or not self._texts():
                self.a.asked_here.add(asks)
                # not opened as a question: a yes to something else must not answer it
                self.hold(f"Your {title} needs your okay before it can start. Say: what's waiting.")
            return
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise  # core is shutting down
            return  # halted
        except Exception as e:
            audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="agents")
            reply, piece, answered = AGENT_BROKE, "", False
        finally:
            schedules.wait(self.conn, name, asks)
            if not asks:
                self.a.skills.forget(name)
        if not answered and tries < schedules.TRIES:
            self.again[name] = (tries, t, plan)
            return
        if all(r["off"] for r in schedules.rows(self.conn, name)):  # turned off meanwhile
            return
        await self._hand_over(f"Your {title}: {reply}", piece)

    async def _hand_over(self, said: str, piece: str) -> None:
        """What an agent made unasked: spoken at the laptop if they are there, else texted with the piece."""
        if self.here() or not self._texts():
            self.hold(said)
            return
        whole = f"{said}\n\n{piece}".strip()
        long = piece and len(whole) > notify.MAX_TEXT and not is_halted(self.conn)
        sent = long and await self.a.text_piece(piece)
        if self._texts():
            self.hold(notify.PhoneOnly(said if sent else whole))
        else:  # limited meanwhile
            self.hold(said)
        audit(self.conn, "core", "message.owner", "delivered", 1, agent=True)

    async def agents_loop(self) -> None:
        while True:  # its own loop: a run takes minutes and must not hold up the warnings or the brief
            await asyncio.sleep(60)
            try:
                await self.run_agents()
            except Exception as e:
                audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="agents")
                await asyncio.sleep(60)

    async def alert_loop(self) -> None:
        while True:  # its own loop, so a slow or failing phone service can never hold up reminders
            await asyncio.sleep(30)
            try:
                # a call lasts minutes and runs on by itself, so that an approval that comes up meanwhile
                # still gets its text at once. ring.last and ringer.lock keep it to one call.
                await self.send_alerts(wait=False)
            except Exception as e:
                audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="alert")
                await asyncio.sleep(60)

    async def answer_loop(self) -> None:
        """Wait for calls from the owner, one after another (spec/SPEC-calls.md, section 3.1)."""
        await asyncio.sleep(ANSWER_FIRST)
        while True:
            try:
                pause = await self.take_call()
            except Exception as e:
                audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="call")
                pause = ANSWER_RETRY
            await asyncio.sleep(pause)

    async def take_call(self) -> float:
        """Wait for one call, and talk. Returns how long to pause before the next wait."""
        if not callctl.can_answer(self.s) or is_halted(self.conn):
            return ANSWER_IDLE
        called = False

        def picked() -> None:
            nonlocal called
            called = self.on_call = True
            self.a.track(self.listening)  # from now on a halt hangs up

        self.listening = asyncio.create_task(
            callctl.answer(self.s, self.conn, self.a, hold=self.hold, picked=picked)
        )
        try:
            await asyncio.wait({self.listening})  # never raises what the task raised
            reason = _why(self.listening)
        finally:
            self.listening.cancel()  # core is shutting down
            self.listening, self.on_call = None, False
        if called:
            self.not_taking = None
        elif reason:
            if reason != self.not_taking:  # a night without internet leaves one row
                self.not_taking = reason
                audit(self.conn, "core", "message.owner", "not taking calls", 1, reason=reason)
            return ANSWER_RETRY
        return ANSWER_PAUSE

    async def _send_noted(self, s: Settings, text: str) -> int:
        """notify.send for the video factory: a yes after it may be meant for it, and not for a question."""
        async with self.a.sending:
            sent = None
            try:
                sent = await notify.send(s, text)
            finally:
                self.a.note_text(sent, unasked=True)
            return sent

    async def video_loop(self) -> None:
        videos.SENDER.set(self._send_noted)
        pause = 600
        while True:  # its own loop: a render takes minutes and must never hold up anything else
            await asyncio.sleep(pause)
            pause = 600
            try:
                if await videos.tick(self.s, self.conn) == "upload" and videos.settled(self.conn):
                    pause = 5
            except Exception as e:
                audit(self.conn, "core", "video.error", "failed", error=type(e).__name__)
                await asyncio.sleep(600)

    async def call_loop(self) -> None:
        self.recover_calls()
        while True:  # its own loop: a window that stops reading can hold up the reminders
            await asyncio.sleep(1)
            try:
                self.ring_due()
            except Exception as e:
                audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="call due")
                await asyncio.sleep(60)

    async def text_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                await self.text_kept()
            except Exception as e:
                audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="text later")
                await asyncio.sleep(60)

    async def carousell_loop(self) -> None:
        # by text wherever the owner is: they asked for these on Telegram (2026-12-30)
        self.a.carousell.tell = lambda text: self.hold(notify.PhoneOnly(text) if self._texts() else text)
        while True:
            await asyncio.sleep(CAROUSELL_EVERY)
            try:
                # a task that a halt cancels: that closes the pipe, so hands stops before its next press
                task = asyncio.create_task(self.a.carousell.tick())
                self.a.tasks.add(task)
                task.add_done_callback(self.a.tasks.discard)
                await asyncio.wait({task})
                if not task.cancelled():
                    task.result()
            except Exception as e:
                audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="carousell")
                await asyncio.sleep(600)

    async def reminder_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                await self.deliver_due()
            except Exception as e:  # like respond(): one bad reminder must not take the service down
                audit(self.conn, "core", "core.error", "failed", error=type(e).__name__, where="reminder")
                await asyncio.sleep(60)  # a fault that stays must not add a row to the audit log every second


def _latest(r: sqlite3.Row) -> dict:
    """A due row, a repeat as of the last time it was due: a laptop asleep for a week missed one, not 7."""
    if not r["repeat"]:
        return dict(r) | {"was": r["due"]}
    last = turns(datetime.fromisoformat(r["due"]), r["repeat"], datetime.now(UTC))[0]
    return dict(r) | {"due": last.isoformat(timespec="seconds"), "was": r["due"]}


def _missed(r) -> tuple[str, str]:
    """Why this call was set, and what the laptop says when it was not heard."""
    reason = r["text"].removeprefix("Call: ").rstrip(".")
    about = "" if reason == NO_REASON else f", {reason}"
    due = datetime.fromisoformat(r["due"]).astimezone()
    return reason, f"I tried to call you {spoken_when(due)}{about}".rstrip(".") + "."


def _why(task: asyncio.Task) -> str | None:
    """Why a wait for a call ended, as a fixed code or the type of an error; None when it was cancelled."""
    if task.cancelled():
        return None
    return type(e).__name__ if (e := task.exception()) else task.result().reason


async def serve(s: Settings) -> None:
    conn = open_store(s.db_path)
    server = Server(s, conn)
    srv = await server.start()
    audit(conn, "core", "core.start", "started")
    async with srv:
        jobs = [srv.serve_forever(), server.reminder_loop(), server.call_loop()]
        jobs += [server.alert_loop(), server.nudge_loop(), server.text_loop(), server.carousell_loop()]
        jobs.append(server.agents_loop())
        if youtube.configured(s):  # the video factory runs only once the channel is signed in
            jobs.append(server.video_loop())
        if notify.configured(s):  # the same bot that alerts also takes texts
            jobs.append(Texting(s, conn, server.a, server.hold, server.call_me).run())
        # calls and voice notes need core's own copy of the speech models; prepare() never raises, a failure
        # leaves a fixed code
        if callctl.enabled(s) or notify.configured(s):
            jobs.append(callctl.prepare(s))
        if callctl.enabled(s):
            jobs.append(server.answer_loop())
        await asyncio.gather(*jobs)
