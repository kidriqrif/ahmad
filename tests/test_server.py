import asyncio
import contextlib
import json
import time
import uuid

import pytest
from conftest import FakeBrain

from ahmad.assistant import Assistant
from ahmad.core import pipes, videos, win32
from ahmad.core.store import is_halted, now, set_state
from ahmad.policy import LEARN_AFTER, Action, load_rules
from ahmad.server import Server
from ahmad.voice.client import CoreClient

ME = win32.current_sid()
SOMEONE_ELSE = "S-1-5-21-1111111111-2222222222-3333333333-1001"


async def _talk(pipe, *msgs):
    r, w = await pipes.connect(pipe, limit=64 * 1024)
    for m in msgs:
        w.write(json.dumps(m).encode() + b"\n")
    await w.drain()
    return r, w


async def _until_done(r, mid):
    out = []
    while True:
        msg = json.loads(await asyncio.wait_for(r.readline(), 5))
        if msg["type"] == "done" and msg["id"] == mid:
            return out
        out.append(msg)


async def test_round_trip_and_who_may_open_the_pipe(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        r, w = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "how are you"})
        assert [m["text"] for m in await _until_done(r, 1)] == ["from nim"]
        assert win32.handle_owner(pipes.handle(w)) == ME
        assert win32.handle_sids(pipes.handle(w)) == {ME, win32.SYSTEM}  # nobody else, not even Everyone
        w.close()


async def test_pipe_admits_the_owner_account_and_no_other(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=SOMEONE_ELSE)
    async with await srv.start():
        _r, w = await pipes.connect(settings.ahmad_pipe, limit=1024)
        assert win32.handle_sids(pipes.handle(w)) == {ME, SOMEONE_ELSE, win32.SYSTEM}
        w.close()


async def test_a_second_core_cannot_take_the_pipe(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        with pytest.raises(pipes.PipeTaken):
            await srv.start()


async def test_frontend_will_not_talk_to_a_pipe_someone_else_made(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        with pytest.raises(ConnectionError, match="core account"):
            await CoreClient(settings.ahmad_pipe, trusted={SOMEONE_ELSE}).connect()


def test_unknown_owner_is_a_config_error(settings, conn, brains):
    bad = settings.model_copy(update={"ahmad_owner": "no-such-user-here"})
    with pytest.raises(ValueError, match="AHMAD_OWNER"):
        Server(bad, conn, Assistant(bad, conn, brains))


async def test_client_asks_and_hears(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains))  # the owner comes from the settings
    async with await srv.start():
        c = CoreClient(settings.ahmad_pipe)
        await c.connect(alerts=True)
        assert [line async for line in c.ask("how are you")] == ["from nim"]
        assert len(srv.clients) == 1
        await c.close()
        await asyncio.sleep(0.1)
        assert not srv.clients  # a frontend that hung up is forgotten


async def test_non_owner_is_refused(settings, conn, brains):
    # this account may open the pipe (it made it), which is exactly the core account's position
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=SOMEONE_ELSE)
    async with await srv.start():
        r, w = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "how are you"})
        try:
            assert await asyncio.wait_for(r.read(), 5) == b""  # closed without an answer
        except ConnectionError:
            pass
        assert brains["nim"].calls == 0
        refused = conn.execute("SELECT detail FROM audit WHERE kind='ipc.connect'").fetchone()
        assert ME in refused["detail"]  # Windows said who it was
        w.close()


async def test_kill_switch_over_the_pipe_cancels_hung_work(settings, conn):
    hanging = {k: FakeBrain(hang=True) for k in ("claude", "nim", "judge")}
    srv = Server(settings, conn, Assistant(settings, conn, hanging), owner_sid=ME)
    async with await srv.start():
        r, w = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "tell me a joke"})
        await asyncio.sleep(0.05)
        t = time.monotonic()
        w.write(b'{"type": "hear", "id": 2, "text": "Ahmad stop everything"}\n')
        await w.drain()
        msgs = [json.loads(await asyncio.wait_for(r.readline(), 1)) for _ in range(3)]
        # The cancel must not wait for the hung brain (that would be seconds). 0.1 s was too tight for shared
        # CI runners, which took 0.11 s and 0.16 s on two runs.
        assert time.monotonic() - t < 0.5
        assert {(m["type"], m["id"]) for m in msgs} == {("say", 2), ("done", 2), ("done", 1)}
        assert is_halted(conn)
        w.close()


async def test_request_cancelled_before_it_starts_still_gets_done(settings, conn):
    hanging = {k: FakeBrain(hang=True) for k in ("claude", "nim", "judge")}
    srv = Server(settings, conn, Assistant(settings, conn, hanging), owner_sid=ME)
    async with await srv.start():
        # both lines in one write, so the halt lands before the first request has run at all
        r, w = await _talk(
            settings.ahmad_pipe,
            {"type": "hear", "id": 1, "text": "tell me a joke"},
            {"type": "hear", "id": 2, "text": "stop everything"},
        )
        msgs = [json.loads(await asyncio.wait_for(r.readline(), 1)) for _ in range(3)]
        assert sorted((m["type"], m["id"]) for m in msgs) == [("done", 1), ("done", 2), ("say", 2)]
        try:
            extra = await asyncio.wait_for(r.readline(), 0.2)
        except TimeoutError:
            extra = b""
        assert extra == b""  # done only once
        w.close()


async def test_done_is_sent_once_even_if_cancelled_while_it_drains(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    real_send, stuck = srv.send, asyncio.Event()

    async def slow_send(w, msg):  # the done frame goes out, then drain() hangs on a slow frontend
        took = await real_send(w, msg)
        if msg["type"] == "done":
            await stuck.wait()
        return took

    srv.send = slow_send
    async with await srv.start():
        r, w = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "how are you"})
        try:
            assert [m["text"] for m in await _until_done(r, 1)] == ["from nim"]
            srv.a.halt()  # cancels every request still running
            try:
                extra = await asyncio.wait_for(r.readline(), 0.2)
            except TimeoutError:
                extra = b""
            assert extra == b""  # no second done
        finally:
            stuck.set()
            w.close()


class Frontend:
    def __init__(self, on_drain):
        self.texts, self.on_drain = [], on_drain

    def is_closing(self):
        return False

    def write(self, b):
        self.texts.append(json.loads(b)["text"])

    async def drain(self):
        self.on_drain()


def _due(conn, *texts):
    for t in texts:
        conn.execute("INSERT INTO reminders(due, text, created) VALUES (?, ?, ?)", (now(), t, now()))
    return lambda t: conn.execute("SELECT delivered FROM reminders WHERE text=?", (t,)).fetchone()[0]


async def test_reminder_cancelled_mid_delivery_is_not_spoken(settings, conn):
    delivered = _due(conn, "Reminder: stretch.", "Reminder: eat.")
    cancel = "UPDATE reminders SET cancelled=? WHERE text='Reminder: eat.'"
    srv = Server(settings, conn, assistant=object(), owner_sid=ME)
    fe = Frontend(lambda: conn.execute(cancel, (now(),)))  # "cancel my reminders" lands while one is sent
    srv.clients.add(fe)
    assert await srv.deliver_due() == 1
    assert fe.texts == ["Reminder: stretch."]
    assert delivered("Reminder: stretch.") and not delivered("Reminder: eat.")


async def test_halt_mid_delivery_holds_the_rest(settings, conn):
    delivered = _due(conn, "Reminder: stretch.", "Reminder: eat.")
    srv = Server(settings, conn, assistant=object(), owner_sid=ME)
    fe = Frontend(lambda: set_state(conn, "halt", "1"))
    srv.clients.add(fe)
    assert await srv.deliver_due() == 1
    assert fe.texts == ["Reminder: stretch."]
    assert not delivered("Reminder: eat.")  # still due, for after "carry on"


async def test_garbage_lines_are_ignored(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        r, w = await _talk(settings.ahmad_pipe, {"nope": 1})
        w.write(b"not json\n")
        w.write(b'{"type": "hear", "id": 3, "text": "how are you"}\n')
        await w.drain()
        assert [m["text"] for m in await _until_done(r, 3)] == ["from nim"]
        w.close()


async def test_follow_up_turns_cannot_loosen(settings, conn, brains):
    from ahmad.core.store import set_state

    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    set_state(conn, "halt", "1")
    async with await srv.start():
        r, w = await _talk(
            settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "carry on", "verified": False}
        )
        await _until_done(r, 1)
        assert is_halted(conn)
        w.write(b'{"type": "hear", "id": 2, "text": "carry on", "verified": "no"}\n')  # only False lowers
        await w.drain()
        await _until_done(r, 2)
        assert not is_halted(conn)
        w.close()


async def test_alerts_go_only_to_subscribers(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        _r, w = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "what time is it"})
        await asyncio.sleep(0.05)
        assert not srv.clients  # a text client that never reads alerts must not swallow reminders
        r2, w2 = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        assert len(srv.clients) == 1
        w.close()
        w2.close()


async def test_client_drops_replies_it_gave_up_on():
    async def core(r, w):
        w.write(b'{"type": "say", "id": 99, "text": "stale"}\n')  # for a request cut off by a barge-in
        w.write(b'{"type": "say", "id": null, "text": "stretch", "alert": true}\n')
        await w.drain()
        w.close()

    pipe = rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}"
    async with await pipes.serve(pipe, core, allow=ME, limit=1024):
        c = CoreClient(pipe)
        await c.connect()
        assert await asyncio.wait_for(c.alerts.get(), 1) == "stretch"
        assert c.alerts.empty()  # the stale reply was never treated as a reminder
        await c.close()


async def test_one_failed_delivery_does_not_stop_the_reminder_loop(settings, conn, monkeypatch):
    srv = Server(settings, conn, assistant=object(), owner_sid=ME)
    calls = []

    async def deliver_due():
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("not a time")  # not a database error
        return 0

    srv.deliver_due = deliver_due
    real_sleep = asyncio.sleep
    waits = []

    async def quick(seconds):
        waits.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", quick)
    task = asyncio.create_task(srv.reminder_loop())
    while len(calls) < 2 and not task.done():
        await real_sleep(0)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert len(calls) >= 2, "the loop ended after the first failure"
    ((detail,),) = conn.execute("SELECT detail FROM audit WHERE kind='core.error'").fetchall()
    assert json.loads(detail) == {"error": "ValueError", "where": "reminder"}  # never the error's own words
    assert 60 in waits, "a failing loop must back off, or a lasting fault fills the audit log"


async def test_an_error_while_answering_is_recorded_without_its_words(settings, conn):
    class Broken:
        async def hear(self, text, verified):
            raise ValueError(f"could not read {text}")
            yield

    srv, said = Server(settings, conn, assistant=Broken(), owner_sid=ME), []

    async def send(writer, msg):
        said.append(msg)

    srv.send = send
    await srv.respond(None, 1, "my secret")
    ((detail,),) = conn.execute("SELECT detail FROM audit WHERE kind='core.error'").fetchall()
    assert json.loads(detail) == {"error": "ValueError", "where": "answer"} and "secret" not in str(said)


async def test_the_next_video_starts_soon_only_when_nothing_waits_for_another_try(
    settings, conn, monkeypatch
):
    srv = Server(settings, conn, assistant=object(), owner_sid=ME)
    waits, settled = [], iter([True, False])

    async def tick(*a):
        return "upload"

    async def quick(seconds):
        waits.append(seconds)
        if len(waits) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(videos, "tick", tick)
    monkeypatch.setattr(videos, "settled", lambda conn: next(settled))
    monkeypatch.setattr(asyncio, "sleep", quick)
    with pytest.raises(asyncio.CancelledError):
        await srv.video_loop()
    assert waits == [600, 5, 600]


async def _heard(r):
    return json.loads(await asyncio.wait_for(r.readline(), 5))


async def test_a_voice_turn_is_shown_to_the_other_windows_and_never_to_the_one_that_spoke(
    settings, conn, brains
):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})  # the chat window
        await asyncio.sleep(0.05)
        rv, wv = await _talk(
            settings.ahmad_pipe,
            {"type": "hello", "alerts": True},  # the voice daemon, also subscribed to reminders
            {"type": "hear", "id": 1, "text": "how are you", "voice": True},
        )
        mine = await _until_done(rv, 1)
        assert [(m["type"], m["text"]) for m in mine] == [("say", "from nim")]  # no copy of its own turn
        asked, answered = await _heard(rw), await _heard(rw)
        turn = asked.pop("turn")
        assert asked == {"type": "heard", "who": "you", "text": "how are you"}
        assert answered == {"type": "heard", "who": "ahmad", "text": "from nim", "turn": turn}
        wv.write(json.dumps({"type": "hear", "id": 1, "text": "and now", "voice": True}).encode() + b"\n")
        assert (await _heard(rw))["turn"] != turn  # the same id from a voice that started over
        ww.close()
        wv.close()


async def test_a_window_that_stops_reading_cannot_hold_up_a_voice_turn(settings, conn, brains, monkeypatch):
    monkeypatch.setattr("ahmad.server.MIRROR_WAIT", 0.2)
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    stuck = asyncio.Event()
    real_send = srv.send

    async def send(writer, msg):
        if msg.get("type") == "heard":
            await stuck.wait()  # a window whose connection never drains
        return await real_send(writer, msg)

    monkeypatch.setattr(srv, "send", send)
    async with await srv.start():
        _rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        rv, wv = await _talk(
            settings.ahmad_pipe,
            {"type": "hello", "alerts": True},
            {"type": "hear", "id": 1, "text": "how are you", "voice": True},
        )
        mine = await asyncio.wait_for(_until_done(rv, 1), 3)  # finishes although the other window is stuck
        assert [(m["type"], m["text"]) for m in mine] == [("say", "from nim")]
        await asyncio.sleep(0.5)  # the stuck copies give up instead of piling up
        assert not srv.pending
        ww.close()
        wv.close()


async def test_a_turn_that_was_not_spoken_is_not_shown_and_keys_in_one_are_hidden(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        _r, w = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "how are you"})  # typed
        await _until_done(_r, 1)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(rw.readline(), 0.3)
        key = "nvapi-" + "a1b2c3d4e5f6g7h8"
        _r2, w2 = await _talk(
            settings.ahmad_pipe, {"type": "hear", "id": 2, "text": f"my key is {key}", "voice": True}
        )
        await _until_done(_r2, 2)
        assert key not in (await _heard(rw))["text"]
        for x in (ww, w, w2):
            x.close()


async def test_a_voice_turn_is_never_written_to_the_audit_log(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        _rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        r, w = await _talk(
            settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "zebra quartz marmalade", "voice": True}
        )
        await _until_done(r, 1)
        dump = " ".join(str(tuple(x)) for x in conn.execute("SELECT * FROM audit"))
        assert "marmalade" not in dump
        ww.close()
        w.close()


async def test_the_client_hands_a_shown_turn_to_its_window_and_nothing_else():
    async def core(r, w):
        w.write(b'{"type": "heard", "who": "you", "text": "open notepad"}\n')
        w.write(b'{"type": "heard", "who": "someone", "text": "x"}\n')  # not one of the two speakers
        w.write(b'{"type": "heard", "who": "ahmad", "text": 5}\n')  # not text
        w.write(b'{"type": "heard", "who": "ahmad", "text": "Opened notepad."}\n')
        w.write(b'{"type": "say", "id": null, "text": "stretch", "alert": true}\n')
        await w.drain()
        w.close()

    pipe = rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}"
    async with await pipes.serve(pipe, core, allow=ME, limit=1024):
        c = CoreClient(pipe)
        shown = []
        c.on_heard = lambda who, text, _turn: shown.append((who, text))
        await c.connect()
        assert await asyncio.wait_for(c.alerts.get(), 1) == "stretch"  # everything before it has been read
        assert shown == [("you", "open notepad"), ("ahmad", "Opened notepad.")]
        assert c.alerts.empty()  # a shown turn is never spoken as a reminder
        await c.close()


async def test_asking_by_voice_says_so_to_core():
    seen = []

    async def core(r, w):
        seen.append(json.loads(await r.readline()))
        w.write(b'{"type": "done", "id": 1}\n')
        await w.drain()
        w.close()

    pipe = rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}"
    async with await pipes.serve(pipe, core, allow=ME, limit=1024):
        c = CoreClient(pipe)
        await c.connect()
        assert [x async for x in c.ask("hi", voice=True)] == []
        await c.close()
    assert seen == [{"type": "hear", "id": 1, "text": "hi", "voice": True}]


SHOWN = {"type": "show", "what": "dashboard"}


async def _take(r, n):
    return [await _heard(r) for _ in range(n)]


def _audit_rows(conn):
    return conn.execute("SELECT count(*) FROM audit").fetchone()[0]


@pytest.mark.parametrize("said", ["show the dashboard", "Hey Ahmad, please bring up the dashboard!"])
async def test_asking_for_the_dashboard_opens_it_in_every_window_the_asker_too(settings, conn, brains, said):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})  # another window
        await asyncio.sleep(0.05)
        before = _audit_rows(conn)
        ra, wa = await _talk(  # the window the owner typed in
            settings.ahmad_pipe, {"type": "hello", "alerts": True}, {"type": "hear", "id": 1, "text": said}
        )
        asked = await _take(ra, 3)  # the order of the reply and the show is not promised
        assert sorted(m["type"] for m in asked) == ["done", "say", "show"]
        assert SHOWN in asked
        assert {"type": "say", "id": 1, "text": "Opening the dashboard."} in asked
        assert await _take(rw, 1) == [SHOWN]
        for r in (ra, rw):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(r.readline(), 0.2)  # nothing more, and nothing twice
        assert sum(b.calls for b in brains.values()) == 0  # it never reaches a brain
        assert _audit_rows(conn) == before  # display only: no audit row, so the phrase is never logged
        ww.close()
        wa.close()


async def test_a_speaker_who_is_not_verified_is_refused_and_nothing_is_shown(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        before = _audit_rows(conn)
        ra, wa = await _talk(  # a follow-up turn: heard without a key press
            settings.ahmad_pipe,
            {"type": "hello", "alerts": True},
            {"type": "hear", "id": 1, "text": "show the dashboard", "verified": False},
        )
        assert await _take(ra, 2) == [
            {
                "type": "say",
                "id": 1,
                "text": "I can only show that to you, and I could not confirm it is you.",
            },
            {"type": "done", "id": 1},
        ]
        for r in (ra, rw):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(r.readline(), 0.3)  # no show, to anyone
        assert sum(b.calls for b in brains.values()) == 0
        assert _audit_rows(conn) == before
        ww.close()
        wa.close()


async def test_nothing_is_shown_while_the_computer_is_being_worked(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        async with srv.a.computer.lock:  # busy: what arrives may be Ahmad's own typing
            ra, wa = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "show the dashboard"})
            msgs = await _until_done(ra, 1)
        assert [m["text"] for m in msgs] == [
            "I can only show that to you, and I could not confirm it is you."
        ]
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(rw.readline(), 0.3)
        ww.close()
        wa.close()


@pytest.mark.parametrize(
    ("said", "what", "answer"),
    [
        ("show me my reminders", "reminders", "Opening your reminders."),
        ("go to the chat", "chat", "Opening the chat."),
    ],
)
async def test_a_page_asked_for_aloud_is_only_shown_never_mirrored(
    settings, conn, brains, said, what, answer
):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})  # the window
        await asyncio.sleep(0.05)
        ra, wa = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": said, "voice": True})
        assert [m["text"] for m in await _until_done(ra, 1)] == [answer]
        assert await _take(rw, 1) == [{"type": "show", "what": what}]
        with pytest.raises(TimeoutError):  # no "heard": the question would cover the page
            await asyncio.wait_for(rw.readline(), 0.2)
        ww.close()
        wa.close()


async def test_the_dashboard_still_opens_while_halted(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    set_state(conn, "halt", "1")
    async with await srv.start():
        rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        ra, wa = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "dashboard"})
        assert [m["text"] for m in await _until_done(ra, 1)] == ["Opening the dashboard."]
        assert await _take(rw, 1) == [SHOWN]
        assert is_halted(conn)  # it only displays; it does not resume anything
        ww.close()
        wa.close()


async def _say(r, w, text, **kw):
    """One turn over the pipe, answered to the end: the lines Ahmad said."""
    w.write(json.dumps({"type": "hear", "id": 1, "text": text, **kw}).encode() + b"\n")
    await w.drain()
    return [m["text"] for m in await _until_done(r, 1) if m["type"] == "say"]


def _handle_messages(srv):
    """Let messages be sent; the list says who was really messaged."""
    ran = []

    async def message(act):
        ran.append(act.target)
        return f"Sent to {act.target}."

    srv.a.gate.register("message.contact", message)
    return ran


async def _queue(srv, who):
    """A message waiting for the owner's yes."""
    await srv.a.gate.run(Action("message.contact", target=who, summary=f"message {who}"))


@pytest.mark.parametrize("verified", [True, False])
async def test_asking_for_the_dashboard_closes_an_open_approval_but_keeps_it_queued(
    settings, conn, brains, verified
):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    ran = _handle_messages(srv)
    await _queue(srv, "Sam")
    async with await srv.start():
        r, w = await _talk(settings.ahmad_pipe)
        assert (await _say(r, w, "what's waiting"))[0].startswith("One thing's waiting.")
        await _say(
            r, w, "show the dashboard", verified=verified
        )  # refused or shown: not an answer either way
        assert await _say(r, w, "yes") == ["from nim"]  # so the question is closed and "yes" is only a word
        assert ran == []
        assert (await _say(r, w, "what's waiting"))[0].startswith("One thing's waiting.")  # still queued
        assert await _say(r, w, "yes") == ["Sent to Sam."]
        assert ran == ["Sam"]
        w.close()


@pytest.mark.parametrize("verified", [True, False])
async def test_asking_for_the_dashboard_closes_an_open_learning_offer(settings, conn, brains, verified):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    _handle_messages(srv)
    async with await srv.start():
        r, w = await _talk(settings.ahmad_pipe)
        for i in range(LEARN_AFTER):
            await _queue(srv, f"p{i}")
            await _say(r, w, "what's waiting")
            reply = await _say(r, w, "yes")
        assert "Want me to stop asking?" in reply[0]
        await _say(r, w, "show the dashboard", verified=verified)
        assert await _say(r, w, "yes") == ["from nim"]  # the offer is closed, so this accepts nothing
        assert load_rules(settings.ahmad_home / "autonomy.yaml") == {}
        w.close()


async def test_a_yes_sent_just_before_the_dashboard_still_answers_the_open_approval(settings, conn, brains):
    """Both lines arrive in one read: the dashboard line must not close the question under the yes."""
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    ran = _handle_messages(srv)
    await _queue(srv, "Sam")
    async with await srv.start():
        r, w = await _talk(settings.ahmad_pipe)
        assert (await _say(r, w, "what's waiting"))[0].startswith("One thing's waiting.")
        yes = {"type": "hear", "id": 1, "text": "yes"}
        show = {"type": "hear", "id": 2, "text": "show the dashboard"}
        w.write(json.dumps(yes).encode() + b"\n" + json.dumps(show).encode() + b"\n")
        await w.drain()
        said, done = {}, set()
        while done != {1, 2}:
            msg = json.loads(await asyncio.wait_for(r.readline(), 5))
            if msg["type"] == "done":
                done.add(msg["id"])
            elif msg["type"] == "say":
                said[msg["id"]] = msg["text"]
        assert said == {1: "Sent to Sam.", 2: "Opening the dashboard."}
        assert ran == ["Sam"]
        w.close()


@pytest.mark.parametrize(
    "said",
    ["what is on my dashboard tomorrow", "the dashboard looks ugly", "show the dashboard and open notepad"],
)
async def test_a_sentence_that_only_mentions_the_dashboard_opens_nothing(settings, conn, brains, said):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        ra, wa = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 1, "text": said})
        assert [m["text"] for m in await _until_done(ra, 1)] == ["from nim"]  # an ordinary question
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(rw.readline(), 0.3)
        ww.close()
        wa.close()


async def test_a_window_that_stops_reading_cannot_hold_up_opening_the_dashboard(
    settings, conn, brains, monkeypatch
):
    monkeypatch.setattr("ahmad.server.MIRROR_WAIT", 0.2)
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    stuck = asyncio.Event()
    real_send = srv.send

    async def send(writer, msg):
        if msg.get("type") == "show":
            await stuck.wait()  # a window whose connection never drains
        return await real_send(writer, msg)

    monkeypatch.setattr(srv, "send", send)
    async with await srv.start():
        _rw, ww = await _talk(settings.ahmad_pipe, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        ra, wa = await _talk(
            settings.ahmad_pipe,
            {"type": "hello", "alerts": True},
            {"type": "hear", "id": 1, "text": "show the dashboard"},
        )
        msgs = await asyncio.wait_for(_until_done(ra, 1), 3)  # answered although the shows are stuck
        assert [m["text"] for m in msgs] == ["Opening the dashboard."]
        await asyncio.sleep(0.5)  # the stuck copies give up instead of piling up
        assert not srv.pending
        ww.close()
        wa.close()


async def test_the_client_hands_a_show_to_its_window_and_ignores_what_it_cannot_use():
    async def core(r, w):
        w.write(b'{"type": "show", "what": "dashboard"}\n')
        w.write(b'{"type": "show", "what": 5}\n')  # not text
        w.write(b'{"type": "show"}\n')
        w.write(b'{"type": "show", "what": "dashboard", "id": 1}\n')  # an id never makes it an answer
        w.write(b'{"type": "say", "id": null, "text": "stretch", "alert": true}\n')
        await w.drain()
        w.close()

    pipe = rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}"
    async with await pipes.serve(pipe, core, allow=ME, limit=1024):
        c = CoreClient(pipe)
        assert c.on_show is None  # unset: a show is read and dropped
        shown = []
        c.on_show = shown.append
        await c.connect()
        assert await asyncio.wait_for(c.alerts.get(), 1) == "stretch"  # everything before it has been read
        assert shown == ["dashboard", "dashboard"]
        assert c.alerts.empty()  # a show is never spoken as a reminder
        await c.close()


async def test_a_client_without_a_show_handler_or_with_a_broken_one_keeps_reading():
    async def core(r, w):
        w.write(b'{"type": "show", "what": "dashboard"}\n')
        w.write(b'{"type": "say", "id": null, "text": "one", "alert": true}\n')
        w.write(b'{"type": "show", "what": "dashboard"}\n')
        w.write(b'{"type": "say", "id": null, "text": "two", "alert": true}\n')
        await w.drain()
        w.close()

    pipe = rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}"
    async with await pipes.serve(pipe, core, allow=ME, limit=1024):
        c = CoreClient(pipe)
        await c.connect()  # on_show unset
        assert await asyncio.wait_for(c.alerts.get(), 1) == "one"
        await c.close()
    pipe = rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}"
    async with await pipes.serve(pipe, core, allow=ME, limit=1024):
        c = CoreClient(pipe)

        def broken(what):
            raise RuntimeError("boom")

        c.on_show = broken
        await c.connect()
        assert await asyncio.wait_for(c.alerts.get(), 1) == "one"
        assert await asyncio.wait_for(c.alerts.get(), 1) == "two"  # the reader outlived two raising calls
        await c.close()


async def test_a_show_in_the_middle_of_an_ask_or_a_dash_does_not_touch_the_answer():
    async def core(r, w):
        ask = json.loads(await r.readline())
        w.write(b'{"type": "say", "id": 1, "text": "part one"}\n')
        w.write(
            b'{"type": "show", "what": "dashboard", "id": 1, "text": "WRONG"}\n'
        )  # even one with the ask's id
        w.write(b'{"type": "say", "id": 1, "text": "part two"}\n')
        w.write(b'{"type": "show", "what": "dashboard"}\n')
        w.write(b'{"type": "done", "id": 1}\n')
        dash = json.loads(await r.readline())
        w.write(json.dumps({"type": "show", "what": "dashboard", "id": dash["id"]}).encode() + b"\n")
        w.write(json.dumps({"type": "dash", "id": dash["id"], "data": {"core": "ok"}}).encode() + b"\n")
        assert ask["text"] == "hi"
        await w.drain()
        await r.read()
        w.close()

    pipe = rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}"
    async with await pipes.serve(pipe, core, allow=ME, limit=1024):
        c = CoreClient(pipe)
        shown = []
        c.on_show = shown.append
        await c.connect()
        assert [x async for x in c.ask("hi")] == ["part one", "part two"]
        assert await c.dash() == {"core": "ok"}
        assert shown == ["dashboard"] * 3
        await c.close()


async def test_the_client_says_when_a_turn_is_not_verified_and_when_core_goes_away():
    got = []

    async def core(r, w):
        got.append(json.loads(await r.readline()))
        w.write(b'{"type": "say", "id": 1, "text": "half"}\n')
        await w.drain()
        w.close()

    pipe = rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}"
    async with await pipes.serve(pipe, core, allow=ME, limit=1024):
        c = CoreClient(pipe)
        await c.connect()
        said = []
        with pytest.raises(ConnectionError):
            async for line in c.ask("carry on", verified=False):
                said.append(line)
        assert said == ["half"] and got[0]["verified"] is False
        await c.close()
