"""The ring that goes with a repeated phone alert: when it rings, how often, and that a failure is quiet."""

import asyncio
import json
import sqlite3
from datetime import timedelta

import pytest
from pydantic import SecretStr

from ahmad import server as server_module
from ahmad.assistant import Assistant
from ahmad.core import notify, ringer, store, win32
from ahmad.core.store import open_store
from ahmad.policy import Action
from ahmad.server import RING_MAX, Server

TOKEN = "123456789:AAH_fake-token-0123456789abcdefghijk"  # noqa: S105  (a fake)
SECRET = "ringer-session-SECRET-0123456789"  # noqa: S105  (a fake)
WITH_BOT = {"telegram_bot_token": SecretStr(TOKEN), "telegram_owner_chat_id": "987654321"}


@pytest.fixture
def box(settings, conn, brains, monkeypatch):
    """A server whose text alerts and rings are recorded instead of sent."""
    s = settings.model_copy(update=WITH_BOT)
    a = Assistant(s, conn, brains)

    async def handler(act):
        return "sent"

    a.gate.register("message.contact", handler)
    srv = Server(s, conn, a, owner_sid=win32.current_sid())
    srv.pushed, srv.rung, srv.during = [], [], []
    srv.push_outcome = srv.ring_outcome = None  # None: it works; or an exception to raise

    async def fake_push(_settings):
        if srv.push_outcome:
            raise srv.push_outcome
        srv.pushed.append(1)

    async def fake_ring(_settings):
        srv.rung.append(1)
        srv.during.append([tuple(r) for r in conn.execute("SELECT id, alerts, rings FROM approvals")])
        if srv.ring_outcome:
            raise srv.ring_outcome

    monkeypatch.setattr(notify, "push", fake_push)
    monkeypatch.setattr(ringer, "configured", lambda _s: True)
    monkeypatch.setattr(ringer, "ring", fake_ring)
    return srv, a


async def queue(a, urgent=True, target="Sam"):
    out = await a.gate.run(
        Action("message.contact", target=target, summary=f"message {target}", urgent=urgent)
    )
    return out.approval


def row(conn, n):
    return conn.execute("SELECT * FROM approvals WHERE id=?", (n,)).fetchone()


def age_alert(conn, n, minutes=11):
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=minutes)), n))


def audits(conn, decision):
    rows = conn.execute("SELECT detail FROM audit WHERE kind='message.owner' AND decision=?", (decision,))
    return [json.loads(r["detail"]) for r in rows]


# --- when it rings -------------------------------------------------------------------------------------


async def test_the_first_alert_is_only_text(box, conn):
    srv, a = box
    n = await queue(a)
    assert await srv.send_alerts() == 1
    assert len(srv.pushed) == 1 and srv.rung == [] and row(conn, n)["rings"] == 0
    assert await srv.send_alerts() == 0  # too soon for a repeat: still no ring
    assert srv.rung == []


async def test_the_repeat_ten_minutes_later_rings_with_the_text(box, conn):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    assert await srv.send_alerts() == 1
    assert len(srv.pushed) == 2 and len(srv.rung) == 1 and row(conn, n)["rings"] == 1
    assert audits(conn, "rang") == [{"approvals": [n]}]
    assert await srv.send_alerts() == 0 and len(srv.rung) == 1  # one ring for each repeat


async def test_the_text_and_its_counts_are_written_before_the_phone_rings(box, conn):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    await srv.send_alerts()
    assert srv.during == [[(n, 2, 1)]]  # the alert count and the ring count were already saved


async def test_one_ring_covers_every_approval_due_for_a_repeat(box, conn):
    srv, a = box
    first, second = await queue(a, True, "A"), await queue(a, True, "B")
    await srv.send_alerts()
    age_alert(conn, first)
    age_alert(conn, second)
    third = await queue(a, True, "C")  # new: its first alert is text only
    assert await srv.send_alerts() == 3
    assert len(srv.rung) == 1 and len(srv.pushed) == 2  # one text and one ring for each round
    assert [row(conn, n)["rings"] for n in (first, second, third)] == [1, 1, 0]
    assert audits(conn, "rang") == [{"approvals": [first, second]}]


async def test_each_approval_rings_at_most_three_times(box, conn):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    for _ in range(6):
        age_alert(conn, n)
        await srv.send_alerts()
    assert RING_MAX == 3 and len(srv.rung) == RING_MAX and row(conn, n)["rings"] == RING_MAX
    assert len(srv.pushed) == 7 and row(conn, n)["alerts"] == 7  # the text goes on without the ring


async def test_an_approval_past_its_rings_does_not_stop_the_others_ringing(box, conn):
    srv, a = box
    old, fresh = await queue(a, True, "A"), await queue(a, True, "B")
    await srv.send_alerts()
    conn.execute("UPDATE approvals SET rings=? WHERE id=?", (RING_MAX, old))
    age_alert(conn, old)
    age_alert(conn, fresh)
    await srv.send_alerts()
    assert audits(conn, "rang") == [{"approvals": [fresh]}]
    assert row(conn, old)["rings"] == RING_MAX and row(conn, fresh)["rings"] == 1


async def test_an_approval_that_can_wait_never_rings(box, conn):
    srv, a = box
    n = await queue(a, urgent=False)
    conn.execute("UPDATE approvals SET alerts=1, alerted=? WHERE id=?", (store.now(-timedelta(hours=1)), n))
    assert await srv.send_alerts() == 0 and srv.rung == [] and row(conn, n)["rings"] == 0


async def test_an_answered_approval_does_not_ring(box, conn):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    a.gate.reject(n)
    age_alert(conn, n)
    assert await srv.send_alerts() == 0 and srv.rung == []


async def test_nothing_rings_while_halted_and_it_rings_after_the_resume(box, conn):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    a.halt()
    assert await srv.send_alerts() == 0 and srv.rung == [] and row(conn, n)["rings"] == 0
    store.set_state(conn, "halt", "")
    assert await srv.send_alerts() == 1 and len(srv.rung) == 1 and row(conn, n)["rings"] == 1


async def test_without_a_ringer_the_text_goes_and_nothing_is_counted(box, conn, monkeypatch):
    srv, a = box
    monkeypatch.setattr(ringer, "configured", lambda _s: False)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    assert await srv.send_alerts() == 1
    assert len(srv.pushed) == 2 and srv.rung == [] and row(conn, n)["rings"] == 0
    assert audits(conn, "rang") == [] and audits(conn, "ring failed") == []


@pytest.mark.parametrize("failure", [notify.Unsent("ConnectError"), notify.Refused("HTTP 403")])
async def test_a_repeat_whose_text_failed_still_rings(box, conn, failure):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    srv.push_outcome = failure
    age_alert(conn, n)
    assert await srv.send_alerts() == 1
    assert len(srv.rung) == 1 and row(conn, n)["rings"] == 1 and row(conn, n)["alerts"] >= 2


# --- when the call goes wrong --------------------------------------------------------------------------


async def test_a_failed_call_is_audited_and_the_text_is_still_counted(box, conn):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    srv.ring_outcome = ringer.RingFailed("call refused")
    age_alert(conn, n)
    assert await srv.send_alerts() == 1
    r = row(conn, n)
    assert r["alerts"] == 2 and r["rings"] == 1 and r["alerted"] > store.now(-timedelta(minutes=1))
    assert audits(conn, "ring failed") == [{"approvals": [n], "error": "call refused"}]
    assert len(audits(conn, "alerted")) == 2 and audits(conn, "rang") == []


async def test_an_unexpected_error_in_the_call_does_not_escape_and_leaks_nothing(box, conn):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    srv.ring_outcome = RuntimeError(f"session {SECRET} rejected {TOKEN}")
    age_alert(conn, n)
    assert await srv.send_alerts() == 1  # no exception reaches the alert loop
    assert audits(conn, "ring failed") == [{"approvals": [n], "error": "RuntimeError"}]
    everything = json.dumps([tuple(r) for r in conn.execute("SELECT * FROM audit")])
    assert SECRET not in everything and TOKEN not in everything


async def test_a_call_that_hangs_is_given_up_so_the_alert_loop_goes_on(box, conn, monkeypatch):
    srv, a = box
    release = asyncio.Event()

    async def stuck(_settings):
        await release.wait()

    monkeypatch.setattr(ringer, "ring", stuck)
    monkeypatch.setattr(server_module, "RING_TIMEOUT", 0.05)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    assert await asyncio.wait_for(srv.send_alerts(), 2) == 1
    assert audits(conn, "ring failed") == [{"approvals": [n], "error": "TimeoutError"}]


async def test_a_halt_during_the_call_hangs_up_quietly_with_the_ring_already_counted(box, conn, monkeypatch):
    srv, a = box
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(_settings):
        started.set()
        await release.wait()

    monkeypatch.setattr(ringer, "ring", slow)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    task = asyncio.create_task(srv.send_alerts())
    await started.wait()
    a.halt()  # while the phone is ringing
    assert await asyncio.wait_for(task, 2) == 1  # a missing cancel times out, not hangs
    r = row(conn, n)
    assert r["alerts"] == 2 and r["rings"] == 1  # the text was sent, and this ring is not repeated
    assert audits(conn, "rang") == [] and audits(conn, "ring failed") == []
    store.set_state(conn, "halt", "")
    release.set()  # the second call ends at once instead of waiting out the 90 second limit
    age_alert(conn, n)
    await srv.send_alerts()
    assert row(conn, n)["rings"] == 2  # the next repeat after the resume rings again, still within the cap


async def test_a_shutdown_during_the_call_is_not_swallowed(box, conn, monkeypatch):
    srv, a = box
    started = asyncio.Event()

    async def slow(_settings):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(ringer, "ring", slow)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    task = asyncio.create_task(srv.send_alerts())
    await started.wait()
    task.cancel()  # core is stopping, not a halt
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert row(conn, n)["rings"] == 1


# --- the column ----------------------------------------------------------------------------------------


def test_a_version_3_database_gets_the_rings_column(tmp_path):
    path = tmp_path / "v3.db"
    c = sqlite3.connect(path)
    for m in store.MIGRATIONS[:3]:
        for stmt in store._split(m):
            c.execute(stmt)
    c.execute("PRAGMA user_version=3")
    c.execute(
        "INSERT INTO approvals(kind, action, reason, created, expires, urgent, alerts)"
        " VALUES ('k', '{}', 'r', 'n', 'x', 1, 2)"
    )
    c.commit()
    c.close()
    c = open_store(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == store.VERSION == 4
    r = c.execute("SELECT urgent, alerts, rings FROM approvals").fetchone()
    assert tuple(r) == (1, 2, 0)
