import asyncio
import json
import os
import stat
import time

from conftest import FakeBrain

from ahmad.assistant import Assistant
from ahmad.core.store import is_halted, now, set_state
from ahmad.server import Server
from ahmad.voice.client import CoreClient


async def _talk(path, *msgs):
    r, w = await asyncio.open_unix_connection(path)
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


async def test_round_trip_and_socket_mode(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_uid=os.getuid())
    async with await srv.start():
        assert stat.S_IMODE(settings.socket_path.stat().st_mode) == 0o660
        r, w = await _talk(settings.socket_path, {"type": "hear", "id": 1, "text": "how are you"})
        assert [m["text"] for m in await _until_done(r, 1)] == ["from nim"]
        w.close()


async def test_non_owner_is_refused(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_uid=os.getuid() + 12345)
    async with await srv.start():
        r, w = await _talk(settings.socket_path, {"type": "hear", "id": 1, "text": "how are you"})
        try:
            assert await asyncio.wait_for(r.read(), 5) == b""  # closed without an answer
        except ConnectionResetError:
            pass
        assert brains["nim"].calls == 0
        w.close()


async def test_kill_switch_over_the_socket_cancels_hung_work(settings, conn):
    hanging = {k: FakeBrain(hang=True) for k in ("claude", "nim", "local")}
    srv = Server(settings, conn, Assistant(settings, conn, hanging), owner_uid=os.getuid())
    async with await srv.start():
        r, w = await _talk(settings.socket_path, {"type": "hear", "id": 1, "text": "tell me a joke"})
        await asyncio.sleep(0.05)
        t = time.monotonic()
        w.write(b'{"type": "hear", "id": 2, "text": "Ahmad stop everything"}\n')
        await w.drain()
        msgs = [json.loads(await asyncio.wait_for(r.readline(), 1)) for _ in range(3)]
        assert time.monotonic() - t < 0.1
        assert {(m["type"], m["id"]) for m in msgs} == {("say", 2), ("done", 2), ("done", 1)}
        assert is_halted(conn)
        w.close()


async def test_request_cancelled_before_it_starts_still_gets_done(settings, conn):
    hanging = {k: FakeBrain(hang=True) for k in ("claude", "nim", "local")}
    srv = Server(settings, conn, Assistant(settings, conn, hanging), owner_uid=os.getuid())
    async with await srv.start():
        # both lines in one write, so the halt lands before the first request has run at all
        r, w = await _talk(
            settings.socket_path,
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
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_uid=os.getuid())
    real_send, stuck = srv.send, asyncio.Event()

    async def slow_send(w, msg):  # the done frame goes out, then drain() hangs on a slow frontend
        took = await real_send(w, msg)
        if msg["type"] == "done":
            await stuck.wait()
        return took

    srv.send = slow_send
    async with await srv.start():
        r, w = await _talk(settings.socket_path, {"type": "hear", "id": 1, "text": "how are you"})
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
    srv = Server(settings, conn, assistant=object(), owner_uid=0)
    fe = Frontend(lambda: conn.execute(cancel, (now(),)))  # "cancel my reminders" lands while one is sent
    srv.clients.add(fe)
    assert await srv.deliver_due() == 1
    assert fe.texts == ["Reminder: stretch."]
    assert delivered("Reminder: stretch.") and not delivered("Reminder: eat.")


async def test_halt_mid_delivery_holds_the_rest(settings, conn):
    delivered = _due(conn, "Reminder: stretch.", "Reminder: eat.")
    srv = Server(settings, conn, assistant=object(), owner_uid=0)
    fe = Frontend(lambda: set_state(conn, "halt", "1"))
    srv.clients.add(fe)
    assert await srv.deliver_due() == 1
    assert fe.texts == ["Reminder: stretch."]
    assert not delivered("Reminder: eat.")  # still due, for after "carry on"


async def test_garbage_lines_are_ignored(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_uid=os.getuid())
    async with await srv.start():
        r, w = await _talk(settings.socket_path, {"nope": 1})
        w.write(b"not json\n")
        w.write(b'{"type": "hear", "id": 3, "text": "how are you"}\n')
        await w.drain()
        assert [m["text"] for m in await _until_done(r, 3)] == ["from nim"]
        w.close()


async def test_follow_up_turns_cannot_loosen(settings, conn, brains):
    from ahmad.core.store import set_state

    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_uid=os.getuid())
    set_state(conn, "halt", "1")
    async with await srv.start():
        r, w = await _talk(
            settings.socket_path, {"type": "hear", "id": 1, "text": "carry on", "verified": False}
        )
        await _until_done(r, 1)
        assert is_halted(conn)
        w.write(b'{"type": "hear", "id": 2, "text": "carry on", "verified": "no"}\n')  # only False lowers
        await w.drain()
        await _until_done(r, 2)
        assert not is_halted(conn)
        w.close()


async def test_alerts_go_only_to_subscribers(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_uid=os.getuid())
    async with await srv.start():
        _r, w = await _talk(settings.socket_path, {"type": "hear", "id": 1, "text": "what time is it"})
        await asyncio.sleep(0.05)
        assert not srv.clients  # a text client that never reads alerts must not swallow reminders
        r2, w2 = await _talk(settings.socket_path, {"type": "hello", "alerts": True})
        await asyncio.sleep(0.05)
        assert len(srv.clients) == 1
        w.close()
        w2.close()


async def test_client_drops_replies_it_gave_up_on(tmp_path):
    async def core(r, w):
        w.write(b'{"type": "say", "id": 99, "text": "stale"}\n')  # for a request cut off by a barge-in
        w.write(b'{"type": "say", "id": null, "text": "stretch", "alert": true}\n')
        await w.drain()
        w.close()

    async with await asyncio.start_unix_server(core, tmp_path / "s.sock"):
        c = CoreClient(tmp_path / "s.sock")
        await c.connect()
        assert await asyncio.wait_for(c.alerts.get(), 1) == "stretch"
        assert c.alerts.empty()  # the stale reply was never treated as a reminder
        await c.close()
