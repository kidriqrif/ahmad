"""The ring that goes with a repeated phone alert: when it rings, how often, and that a failure is quiet."""

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from ahmad import server as server_module
from ahmad import texting
from ahmad.assistant import Assistant
from ahmad.core import callctl, callproto, freebusy, notify, ringer, store, win32
from ahmad.core.store import open_store
from ahmad.policy import Action
from ahmad.server import RING_MAX, Server
from tests.conftest import until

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
    srv.pushed, srv.rung, srv.during, srv.stamped, srv.urgent_flags = [], [], [], [], []
    srv.push_outcome = srv.ring_outcome = None  # None: it works; or an exception to raise

    async def fake_push(_settings, urgent=True):
        if srv.push_outcome:
            raise srv.push_outcome
        srv.pushed.append(1)
        srv.urgent_flags.append(urgent)

    async def fake_ring(_settings):
        srv.rung.append(1)
        srv.during.append([tuple(r) for r in conn.execute("SELECT id, alerts, rings FROM approvals")])
        srv.stamped.append(store.get_state(conn, "ring.last"))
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
    """Let time pass: the approval was last alerted `minutes` ago, and so was the last ring of the phone."""
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=minutes)), n))
    if store.get_state(conn, "ring.last"):
        store.set_state(conn, "ring.last", store.now(-timedelta(minutes=minutes)))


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


def age_created(conn, n, minutes=4):
    """The approval has waited `minutes` at the laptop."""
    conn.execute("UPDATE approvals SET created=? WHERE id=?", (store.now(-timedelta(minutes=minutes)), n))


async def test_an_approval_that_can_wait_rings_with_its_first_alert_once_it_waited_three_minutes(box, conn):
    srv, a = box
    n = await queue(a, urgent=False)
    assert await srv.send_alerts() == 0 and srv.pushed == [] and srv.rung == []  # too soon
    age_created(conn, n)
    assert await srv.send_alerts() == 1
    assert len(srv.pushed) == 1 and len(srv.rung) == 1 and row(conn, n)["rings"] == 1


async def test_the_text_says_urgent_only_when_an_urgent_approval_waits(box, conn):
    srv, a = box
    age_created(conn, await queue(a, urgent=False, target="A"))
    await srv.send_alerts()
    assert srv.urgent_flags == [False]
    await queue(a, urgent=True, target="B")  # an urgent one joins: one alert covers both, and it says urgent
    conn.execute("UPDATE approvals SET alerted=?", (store.now(-timedelta(minutes=11)),))
    await srv.send_alerts()
    assert srv.urgent_flags == [False, True]


@pytest.mark.parametrize(
    "half",
    [
        {"google_calendar_client_id": "client"},
        {"google_calendar_refresh_token": SecretStr("token")},
        {"google_calendar_client_id": "client", "google_calendar_client_secret": SecretStr("secret")},
    ],
)
async def test_a_half_made_calendar_setup_holds_the_ring(box, conn, monkeypatch, half):
    srv, a = box
    srv.s = srv.s.model_copy(update=half)
    asked = []

    async def busy(_s):
        asked.append(1)
        return False

    monkeypatch.setattr(freebusy, "busy", busy)
    n = await queue(a, urgent=False)
    age_created(conn, n)
    assert await srv.send_alerts() == 1
    assert len(srv.pushed) == 1 and srv.rung == [] and asked == [] and row(conn, n)["rings"] == 0
    assert audits(conn, "ring held") == [{"approvals": [n], "reason": "the calendar settings are incomplete"}]


async def test_without_a_calendar_the_owner_counts_as_free(box, conn, monkeypatch):
    srv, a = box
    asked = []

    async def busy(_s):
        asked.append(1)
        return True

    monkeypatch.setattr(freebusy, "configured", lambda _s: False)
    monkeypatch.setattr(freebusy, "busy", busy)
    age_created(conn, await queue(a, urgent=False))
    await srv.send_alerts()
    assert asked == [] and len(srv.rung) == 1


async def test_a_free_calendar_lets_it_ring(box, conn, monkeypatch):
    srv, a = box
    monkeypatch.setattr(freebusy, "configured", lambda _s: True)

    async def free(_s):
        return False

    monkeypatch.setattr(freebusy, "busy", free)
    age_created(conn, await queue(a, urgent=False))
    await srv.send_alerts()
    assert len(srv.pushed) == 1 and len(srv.rung) == 1


async def test_a_busy_calendar_means_the_text_only_and_no_ring_is_counted(box, conn, monkeypatch):
    srv, a = box
    asked = []
    monkeypatch.setattr(freebusy, "configured", lambda _s: True)

    async def busy(_s):
        asked.append(1)
        return True

    monkeypatch.setattr(freebusy, "busy", busy)
    n = await queue(a, urgent=False)
    age_created(conn, n)
    assert await srv.send_alerts() == 1
    assert len(srv.pushed) == 1 and srv.rung == [] and row(conn, n)["rings"] == 0
    assert audits(conn, "ring held") == [{"approvals": [n], "reason": "busy"}]
    assert store.get_state(conn, "ring.last")  # stamped, so the calendar is not asked again at once
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=11)), n))
    assert await srv.send_alerts() == 1  # the text goes again, but the question was asked a moment ago
    assert asked == [1] and srv.rung == []


async def test_after_the_meeting_the_next_alert_rings(box, conn, monkeypatch):
    srv, a = box
    busy_now = [True]
    monkeypatch.setattr(freebusy, "configured", lambda _s: True)

    async def answer(_s):
        return busy_now[0]

    monkeypatch.setattr(freebusy, "busy", answer)
    n = await queue(a, urgent=False)
    age_created(conn, n)
    await srv.send_alerts()
    assert srv.rung == []
    busy_now[0] = False
    age_alert(conn, n)  # ten minutes later, for the alert and for the stamp
    await srv.send_alerts()
    assert len(srv.pushed) == 2 and len(srv.rung) == 1 and row(conn, n)["rings"] == 1


@pytest.mark.parametrize(
    "failure",
    [freebusy.Unreadable("the calendar did not answer"), TimeoutError(), RuntimeError("boom SECRET-TOKEN")],
)
async def test_a_calendar_that_cannot_be_read_means_text_only_and_leaks_nothing(
    box, conn, monkeypatch, failure
):
    srv, a = box
    monkeypatch.setattr(freebusy, "configured", lambda _s: True)

    async def broken(_s):
        raise failure

    monkeypatch.setattr(freebusy, "busy", broken)
    n = await queue(a, urgent=False)
    age_created(conn, n)
    assert await srv.send_alerts() == 1
    assert len(srv.pushed) == 1 and srv.rung == [] and row(conn, n)["rings"] == 0
    (held,) = audits(conn, "ring held")
    assert held["approvals"] == [n] and "SECRET-TOKEN" not in json.dumps(held)


async def test_an_urgent_approval_also_waits_for_the_calendar_before_ringing(box, conn, monkeypatch):
    srv, a = box
    monkeypatch.setattr(freebusy, "configured", lambda _s: True)

    async def busy(_s):
        return True

    monkeypatch.setattr(freebusy, "busy", busy)
    n = await queue(a)  # urgent
    await srv.send_alerts()
    age_alert(conn, n)
    await srv.send_alerts()
    assert len(srv.pushed) == 2 and srv.rung == [] and row(conn, n)["rings"] == 0


async def test_a_calendar_that_hangs_is_given_up(box, conn, monkeypatch):
    srv, a = box
    monkeypatch.setattr(freebusy, "configured", lambda _s: True)
    monkeypatch.setattr(server_module, "CALENDAR_TIMEOUT", 0.05)

    async def stuck(_s):
        await asyncio.sleep(30)

    monkeypatch.setattr(freebusy, "busy", stuck)
    n = await queue(a, urgent=False)
    age_created(conn, n)
    assert await asyncio.wait_for(srv.send_alerts(), 5) == 1
    assert srv.rung == [] and audits(conn, "ring held")[0]["approvals"] == [n]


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


# --- the approval changed while the text was going out --------------------------------------------------


@pytest.fixture
def during_push(box, conn, monkeypatch):
    """A repeat alert is due; `change(srv)` runs while its text push is in flight."""
    srv, a = box
    seen = {"change": lambda: None}

    async def push(_settings, urgent=True):
        change, seen["change"] = seen["change"], lambda: None  # only the one push in flight
        change()
        srv.pushed.append(1)

    async def go(change):
        n = await queue(a)
        await srv.send_alerts()
        age_alert(conn, n)
        monkeypatch.setattr(notify, "push", push)
        seen["change"] = lambda: change(n)
        return n

    return srv, a, go


async def test_an_approval_answered_during_the_text_push_is_not_rung_for(during_push, conn):
    srv, a, go = during_push
    n = await go(lambda n: a.gate.reject(n))  # the owner answers at the laptop meanwhile
    assert await srv.send_alerts() == 1  # the text itself went out
    assert srv.rung == [] and row(conn, n)["rings"] == 0 and store.get_state(conn, "ring.last") == ""


async def test_an_approval_that_expires_during_the_text_push_is_not_rung_for(during_push, conn):
    srv, a, go = during_push
    n = await go(
        lambda n: conn.execute(
            "UPDATE approvals SET expires=? WHERE id=?", (store.now(-timedelta(seconds=1)), n)
        )
    )
    assert await srv.send_alerts() == 1
    assert srv.rung == [] and row(conn, n)["rings"] == 0


async def test_a_halt_during_the_text_push_means_no_ring(during_push, conn):
    srv, a, go = during_push
    n = await go(
        lambda n: store.set_state(conn, "halt", "1")
    )  # from another process, so nothing is cancelled
    assert await srv.send_alerts() == 1
    assert srv.rung == [] and row(conn, n)["rings"] == 0
    store.set_state(conn, "halt", "")
    age_alert(conn, n)
    assert await srv.send_alerts() == 1 and len(srv.rung) == 1 and row(conn, n)["rings"] == 1


async def test_only_the_approvals_still_waiting_are_counted(during_push, conn):
    srv, a, go = during_push
    other = await queue(a, True, "B")
    await srv.send_alerts()  # B's first alert
    n = await go(lambda n: a.gate.reject(n))
    age_alert(conn, other)
    assert await srv.send_alerts() == 2 and len(srv.rung) == 1
    assert row(conn, n)["rings"] == 0 and row(conn, other)["rings"] == 1
    assert audits(conn, "rang") == [{"approvals": [other]}]


# --- one ring for the whole phone ----------------------------------------------------------------------


async def test_the_phone_rings_once_in_ten_minutes_whatever_the_approvals(box, conn):
    srv, a = box
    first, second = await queue(a, True, "A"), await queue(a, True, "B")
    await srv.send_alerts()
    age_alert(conn, first)
    assert await srv.send_alerts() == 1 and len(srv.rung) == 1  # only A is due for a repeat
    stamp = store.get_state(conn, "ring.last")
    assert stamp and srv.stamped == [stamp]  # the time was saved before the call
    # B's repeat falls due 5 minutes after A's ring: the text goes, the ring waits and costs B nothing
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=11)), second))
    store.set_state(conn, "ring.last", store.now(-timedelta(minutes=5)))
    assert await srv.send_alerts() == 1 and len(srv.pushed) == 3
    assert len(srv.rung) == 1 and row(conn, second)["rings"] == 0 and row(conn, second)["alerts"] == 2
    assert audits(conn, "rang") == [{"approvals": [first]}]
    # once ten minutes have passed since the ring, the next repeat of B rings
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=11)), second))
    store.set_state(conn, "ring.last", store.now(-timedelta(minutes=11)))
    assert await srv.send_alerts() == 1 and len(srv.rung) == 2 and row(conn, second)["rings"] == 1
    assert store.get_state(conn, "ring.last") > store.now(-timedelta(minutes=1))


async def test_two_approvals_due_a_moment_apart_give_one_call(box, conn):
    srv, a = box
    first, second = await queue(a, True, "A"), await queue(a, True, "B")
    await srv.send_alerts()
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=11)), first))
    await srv.send_alerts()  # A's repeat rings
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=11)), second))
    assert await srv.send_alerts() == 1  # B's repeat is due now, a moment after the ring
    assert len(srv.rung) == 1 and len(srv.pushed) == 3  # the text goes, the phone does not ring again
    assert row(conn, first)["rings"] == 1 and row(conn, second)["rings"] == 0


async def test_a_failed_ring_also_holds_off_the_next_one(box, conn):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    srv.ring_outcome = ringer.RingFailed("call refused")
    age_alert(conn, n)
    await srv.send_alerts()
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=11)), n))
    await srv.send_alerts()  # the ring ended in failure a moment ago: not again at once
    assert len(srv.rung) == 1 and row(conn, n)["rings"] == 1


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
    assert c.execute("PRAGMA user_version").fetchone()[0] == store.VERSION == 10
    r = c.execute("SELECT urgent, alerts, rings FROM approvals").fetchone()
    assert tuple(r) == (1, 2, 0)


# --- two-way calls: the same rules, a different call ----------------------------------------------


@pytest.fixture
def two_way(box, monkeypatch):
    """The box with two-way calling usable and `callctl.place` recorded in place of the plain ring."""
    srv, a = box
    srv.s = srv.s.model_copy(update={"ahmad_calls": True})
    srv.placed = []

    async def place(s, conn_, assistant, *, approvals, urgent, hold, spawn=None):
        srv.rung.append(1)  # the existing checks count calls through this list
        srv.placed.append(
            {
                "approvals": approvals,
                "urgent": urgent,
                "hold": hold,
                "tracked": asyncio.current_task() in a.tasks,  # a halt must be able to reach it
                "stamped": store.get_state(conn_, "ring.last"),
            }
        )
        return callctl.Outcome("owner_hung_up", 5, 1, True)

    async def plain(_s):
        pytest.fail("the plain ring must not run when two-way calling is usable")

    monkeypatch.setattr(callctl, "usable", lambda _s: True)
    monkeypatch.setattr(callctl, "place", place)
    monkeypatch.setattr(ringer, "ring", plain)
    return srv, a


@pytest.mark.parametrize("urgent", [True, False])
async def test_ring_owner_uses_callctl_when_usable(two_way, conn, urgent):
    srv, a = two_way
    n = await queue(a, urgent=urgent)
    if urgent:  # an urgent approval rings from its first repeat on
        await srv.send_alerts()
        age_alert(conn, n)
    else:  # any other rings with its first alert, once it has waited
        age_created(conn, n)
    await srv.send_alerts()
    (placed,) = srv.placed
    assert placed["approvals"] == [n] and placed["urgent"] is urgent
    assert placed["hold"] == srv.hold  # what a call must keep for the laptop goes where a text's does
    assert placed["tracked"] and placed["stamped"]  # a halt reaches it, and the time was saved before it
    assert audits(conn, "rang") == [{"approvals": [n]}] and row(conn, n)["rings"] == 1
    assert audits(conn, "call unavailable") == []


async def test_a_call_is_urgent_when_any_approval_due_is(two_way, conn):
    srv, a = two_way
    calm, loud = await queue(a, False, "A"), await queue(a, True, "B")
    await srv.send_alerts()
    age_created(conn, calm)
    age_alert(conn, calm)
    age_alert(conn, loud)
    await srv.send_alerts()
    (placed,) = srv.placed
    assert placed["approvals"] == [calm, loud] and placed["urgent"] is True


async def test_ring_owner_uses_the_plain_ring_when_off(box, conn, monkeypatch):
    srv, a = box

    async def place(*_a, **_kw):
        pytest.fail("two-way calling is off")

    monkeypatch.setattr(callctl, "place", place)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    await srv.send_alerts()
    assert len(srv.rung) == 1 and audits(conn, "rang") == [{"approvals": [n]}]
    assert audits(conn, "call unavailable") == []  # nothing extra while it is switched off


@pytest.mark.parametrize(
    ("reason", "modules"),
    [("not_installed", ("no_such_module_for_this_test",)), ("models_missing", ("json",))],
)
async def test_unavailable_extra_falls_back_to_plain_ring_and_audits_the_reason(
    box, conn, monkeypatch, reason, modules
):
    srv, a = box
    srv.s = srv.s.model_copy(update={"ahmad_calls": True})
    monkeypatch.setattr(callctl, "EXTRA_MODULES", modules)
    monkeypatch.setattr(callctl, "_models", lambda: SimpleNamespace(ready=lambda _s: False))

    async def place(*_a, **_kw):
        pytest.fail("not usable")

    monkeypatch.setattr(callctl, "place", place)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    await srv.send_alerts()
    assert audits(conn, "call unavailable") == [{"reason": reason}]  # once, with the fixed reason
    assert len(srv.rung) == 1 and audits(conn, "rang") == [{"approvals": [n]}]


async def test_two_failed_calls_in_a_row_make_the_next_ring_the_plain_one(box, conn, monkeypatch):
    """The real callctl.usable and unavailable_reason, with the count that two failed calls leave behind:
    ring_owner audits `call unavailable` once for that ring and rings the plain way; after the cool-down the
    next ring is a call again."""
    srv, a = box
    srv.s = srv.s.model_copy(update={"ahmad_calls": True})
    monkeypatch.setattr(callctl, "EXTRA_MODULES", ("json",))
    monkeypatch.setattr(callctl, "_models", lambda: SimpleNamespace(ready=lambda _s: True))
    monkeypatch.setattr(callctl, "_streak", callctl.FAILURE_LIMIT)
    monkeypatch.setattr(callctl, "_last_failure", callctl._now())
    placed = []

    async def place(*_a, **_kw):
        placed.append(1)
        return callctl.Outcome("owner_hung_up", 5, 1, True)

    monkeypatch.setattr(callctl, "place", place)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    await srv.send_alerts()
    assert placed == [] and len(srv.rung) == 1  # the plain ring, and it is the one ring of this slot
    assert audits(conn, "call unavailable") == [{"reason": "recent_failures"}]  # once, with the fixed reason
    assert audits(conn, "rang") == [{"approvals": [n]}] and row(conn, n)["rings"] == 1

    monkeypatch.setattr(callctl, "_last_failure", callctl._now() - callctl.COOL_DOWN_SECONDS)
    age_alert(conn, n)
    await srv.send_alerts()
    assert placed == [1] and len(srv.rung) == 1  # a call this time, so no second plain ring
    assert len(audits(conn, "call unavailable")) == 1 and row(conn, n)["rings"] == 2


async def test_a_call_that_never_rang_is_audited_as_a_failed_ring(two_way, conn, monkeypatch):
    srv, a = two_way

    async def place(*_a, **_kw):
        raise ringer.RingFailed("the ringer is not signed in")

    monkeypatch.setattr(callctl, "place", place)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    assert await srv.send_alerts() == 1
    assert audits(conn, "ring failed") == [{"approvals": [n], "error": "the ringer is not signed in"}]
    assert audits(conn, "rang") == [] and row(conn, n)["rings"] == 1


async def test_caps_and_checks_are_unchanged_for_calls(two_way, conn, monkeypatch):
    srv, a = two_way
    n = await queue(a)
    await srv.send_alerts()
    for _ in range(6):  # the cap: 3 rings for one approval, however many alerts
        age_alert(conn, n)
        await srv.send_alerts()
    assert len(srv.placed) == RING_MAX == row(conn, n)["rings"]

    spaced = await queue(a, True, "B")  # the spacing: one call in ten minutes for the whole phone
    await srv.send_alerts()
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=11)), spaced))
    store.set_state(conn, "ring.last", store.now(-timedelta(minutes=5)))
    await srv.send_alerts()
    assert len(srv.placed) == RING_MAX and row(conn, spaced)["rings"] == 0

    store.set_state(conn, "ring.last", store.now(-timedelta(minutes=11)))  # a busy calendar: text only
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=11)), spaced))
    monkeypatch.setattr(freebusy, "configured", lambda _s: True)

    async def busy(_s):
        return True

    monkeypatch.setattr(freebusy, "busy", busy)
    await srv.send_alerts()
    assert len(srv.placed) == RING_MAX and audits(conn, "ring held") == [
        {"approvals": [spaced], "reason": "busy"}
    ]

    monkeypatch.setattr(freebusy, "configured", lambda _s: False)
    store.set_state(conn, "ring.last", store.now(-timedelta(minutes=11)))
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=11)), spaced))
    a.halt()  # halted: no call
    await srv.send_alerts()
    assert len(srv.placed) == RING_MAX
    store.set_state(conn, "halt", "")
    conn.execute("UPDATE approvals SET expires=? WHERE id=?", (store.now(-timedelta(minutes=1)), spaced))
    await srv.send_alerts()  # expired: no call
    assert len(srv.placed) == RING_MAX
    conn.execute("UPDATE approvals SET expires=? WHERE id=?", (store.now(timedelta(hours=1)), spaced))
    await srv.send_alerts()  # and with everything clear it calls
    assert len(srv.placed) == RING_MAX + 1


async def test_call_wait_is_not_the_90s_ring_timeout(two_way, conn, monkeypatch):
    srv, a = two_way
    monkeypatch.setattr(
        server_module, "RING_TIMEOUT", 0.01
    )  # the plain ring's limit: a call is not held to it

    async def slow(*_a, **_kw):
        await asyncio.sleep(0.2)
        return callctl.Outcome("silence", 20, 1, True)

    monkeypatch.setattr(callctl, "place", slow)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    await srv.send_alerts()
    assert audits(conn, "rang") == [{"approvals": [n]}] and audits(conn, "ring failed") == []


async def test_a_call_is_given_up_after_the_hard_limit_plus_the_grace(two_way, conn, monkeypatch):
    srv, a = two_way
    monkeypatch.setattr(callproto, "HARD_LIMIT_SECONDS", -4.95)  # the wait is the two limits plus 5 seconds
    monkeypatch.setattr(callproto, "EXIT_GRACE_SECONDS", 0)

    async def stuck(*_a, **_kw):
        await asyncio.Event().wait()

    monkeypatch.setattr(callctl, "place", stuck)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    assert await asyncio.wait_for(srv.send_alerts(), 2) == 1
    assert audits(conn, "ring failed") == [{"approvals": [n], "error": "TimeoutError"}]


async def test_a_halt_during_a_call_cancels_it_with_the_ring_already_counted(two_way, conn, monkeypatch):
    srv, a = two_way
    started = asyncio.Event()

    async def place(*_a, **_kw):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(callctl, "place", place)
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    task = asyncio.create_task(srv.send_alerts())
    await started.wait()
    a.halt()
    assert await asyncio.wait_for(task, 2) == 1
    assert row(conn, n)["rings"] == 1 and audits(conn, "rang") == [] and audits(conn, "ring failed") == []


async def test_a_long_call_does_not_hold_up_the_text_for_a_new_approval(box, conn, monkeypatch):
    srv, a = box
    calling = asyncio.Event()

    async def long_call(_settings):
        calling.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(ringer, "ring", long_call)
    first = await queue(a)
    await srv.send_alerts(wait=False)
    age_alert(conn, first)
    await asyncio.wait_for(srv.send_alerts(wait=False), 2)
    await asyncio.wait_for(calling.wait(), 2)
    second = await queue(a)
    await asyncio.wait_for(srv.send_alerts(wait=False), 2)
    assert row(conn, second)["alerts"] == 1  # texted while the call is still on
    for t in list(srv.pending):
        t.cancel()
    await asyncio.gather(*srv.pending, return_exceptions=True)


# --- the owner calls Ahmad --------------------------------------------------------------------------------


@pytest.fixture
async def taking(two_way, monkeypatch):
    """A server that waits for calls. `calls.do` is what one wait does; the default waits for ever, holding
    the ringer session like the real one."""
    srv, a = two_way
    calls = SimpleNamespace(waits=0, stopped=0, do=None)

    async def answer(_s, _conn, _a, *, hold, picked):
        calls.waits += 1
        async with ringer.lock:
            try:
                await (calls.do(picked) if calls.do else asyncio.Event().wait())
            except asyncio.CancelledError:
                calls.stopped += 1
                raise
        return callctl.Outcome("owner_hung_up", 5, 1, True)

    monkeypatch.setattr(ringer, "lock", asyncio.Lock())
    monkeypatch.setattr(callctl, "answer", answer)
    monkeypatch.setattr(callctl, "can_answer", lambda _s: True)
    for name in ("ANSWER_FIRST", "ANSWER_PAUSE", "ANSWER_IDLE", "ANSWER_RETRY"):
        monkeypatch.setattr(server_module, name, 0.01)
    loop = asyncio.ensure_future(srv.answer_loop())
    yield srv, a, calls
    loop.cancel()
    await asyncio.wait({loop})
    await asyncio.sleep(0)
    assert srv.listening is None and not srv.on_call


async def due(srv, a, conn):
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    return n


async def test_ahmad_stops_waiting_for_calls_to_ring_the_owner_and_then_waits_again(taking, conn):
    srv, a, calls = taking
    n = await due(srv, a, conn)
    await until(lambda: ringer.lock.locked())
    await asyncio.wait_for(srv.send_alerts(), 3)
    assert calls.stopped >= 1 and len(srv.placed) == 1 and row(conn, n)["rings"] == 1
    await until(lambda: ringer.lock.locked())  # and it listens again


async def test_no_ring_while_the_owner_is_on_the_phone_with_ahmad(taking, conn):
    srv, a, calls = taking
    over = asyncio.Event()

    async def talk(picked):
        picked()
        await over.wait()

    calls.do = talk
    srv.listening.cancel() if srv.listening else None
    n = await due(srv, a, conn)
    await until(lambda: srv.on_call)
    assert await srv.send_alerts() == 1  # the text still goes out
    assert srv.placed == [] and row(conn, n)["rings"] == 0  # the ring is not used up
    assert not store.get_state(conn, "ring.last")
    over.set()


async def test_a_halt_hangs_up_on_the_owner_and_nothing_waits_while_halted(taking, conn):
    srv, a, calls = taking

    async def talk(picked):
        picked()
        await asyncio.Event().wait()

    calls.do = talk
    srv.listening.cancel() if srv.listening else None
    await until(lambda: srv.on_call)
    a.halt()
    await until(lambda: not srv.on_call and srv.listening is None)
    seen = calls.waits
    await asyncio.sleep(0.1)
    assert calls.waits == seen


async def test_a_wait_that_keeps_failing_leaves_one_row(taking, conn):
    srv, _, calls = taking

    async def fail(_picked):
        raise OSError("secret server text")

    calls.do = fail
    srv.listening.cancel() if srv.listening else None
    seen = calls.waits
    await until(lambda: calls.waits > seen + 3)
    assert audits(conn, "not taking calls") == [{"reason": "OSError"}]


async def test_an_error_in_the_loop_is_audited_and_ahmad_waits_again(taking, conn, monkeypatch):
    srv, _, calls = taking
    left = [1]

    def can_answer(_s):
        if left:
            left.pop()
            raise OSError("disk")
        return True

    await until(lambda: srv.listening)
    monkeypatch.setattr(callctl, "can_answer", can_answer)
    seen = calls.waits
    srv.listening.cancel()
    await until(lambda: calls.waits > seen)
    (error,) = conn.execute("SELECT detail FROM audit WHERE kind='core.error'").fetchall()
    assert json.loads(error["detail"]) == {"error": "OSError", "where": "call"}


def test_after_a_restart_the_child_of_the_old_core_is_gone_before_a_new_one_connects():
    assert server_module.ANSWER_FIRST > callproto.EXIT_GRACE_SECONDS  # two at once sign the ringer out


def test_a_pause_after_failed_calls_does_not_stop_ahmad_from_answering(settings, monkeypatch):
    monkeypatch.setattr(ringer, "configured", lambda _s: True)
    on = settings.model_copy(update={"ahmad_calls": True})
    for reason, answers in ((None, True), ("recent_failures", True), ("models_missing", False)):
        monkeypatch.setattr(callctl, "unavailable_reason", lambda _s, r=reason: r)
        assert callctl.can_answer(on) is answers
    assert not callctl.can_answer(settings)


# --- the owner texts "call me" ----------------------------------------------------------------------------


async def test_call_me_stops_the_waiting_and_calls_once_with_no_approval(taking, conn):
    srv, a, calls = taking
    said = []

    async def say(text):
        said.append(text)

    await until(lambda: ringer.lock.locked())
    store.set_state(conn, "ring.last", store.now())  # the gap between rings is for calls nobody asked for
    assert srv.call_me(say) == texting.CALLING
    assert srv.call_me(say) == texting.ON_A_CALL
    await until(lambda: not srv.calling)
    assert calls.stopped >= 1 and [(p["approvals"], p["tracked"]) for p in srv.placed] == [([], True)]
    assert said == []
    await until(lambda: ringer.lock.locked())  # and it listens again


async def test_no_ring_for_an_approval_during_a_call_the_owner_asked_for(taking, conn, monkeypatch):
    srv, a, _ = taking
    n = await due(srv, a, conn)
    placed = []

    async def place(*_a, **kw):
        placed.append(kw["approvals"])
        await asyncio.Event().wait()

    monkeypatch.setattr(callctl, "place", place)
    srv.call_me(None)
    await until(lambda: placed)
    assert await srv.send_alerts() == 1  # the text still goes out
    assert placed == [[]] and row(conn, n)["rings"] == 0
    a.halt()  # hangs up
    await until(lambda: not srv.calling)


async def test_a_halt_before_the_call_starts_does_not_block_the_next_one(taking):
    srv, a, _ = taking
    srv.call_me(None)
    a.halt()
    await until(lambda: not srv.calling)
    assert srv.placed == []


@pytest.mark.parametrize(
    ("reason", "connected", "told"),
    [
        ("no_answer", False, False),
        ("declined", False, False),
        ("owner_hung_up", True, False),
        ("media_failed", False, True),
        ("child_died", True, True),  # it broke off in the middle
        ("max_time", True, True),  # it hung before a word was said
        (None, False, True),
    ],
)
async def test_the_owner_is_told_when_the_call_they_asked_for_fails(
    taking, monkeypatch, reason, connected, told
):
    srv, _, _ = taking
    said = []

    async def say(text):
        said.append(text)

    async def place(*_a, **_kw):
        if reason is None:
            raise ringer.RingFailed("the call was refused")
        return callctl.Outcome(reason, 0, 0, connected)

    monkeypatch.setattr(callctl, "place", place)
    srv.call_me(say)
    await until(lambda: not srv.calling)
    assert said == ([texting.CALL_FAILED] if told else [])


async def test_a_slow_failure_text_does_not_hold_the_call(taking, monkeypatch):
    srv, _, _ = taking
    sent = asyncio.Event()

    async def say(text):
        await sent.wait()

    async def place(*_a, **_kw):
        raise ringer.RingFailed("the call was refused")

    monkeypatch.setattr(callctl, "place", place)
    assert srv.call_me(say) == texting.CALLING
    await until(lambda: not srv.calling)  # while the text is still being sent
    assert srv.call_me(say) == texting.CALLING
    sent.set()
    await until(lambda: not srv.calling and not srv.pending)


async def test_an_urgent_approval_rings_at_once_when_the_text_is_refused(box, conn, monkeypatch):
    srv, a = box

    async def refused(_s, urgent=False):
        raise notify.Refused("HTTP 403")

    monkeypatch.setattr(notify, "push", refused)
    n = await queue(a)
    await srv.send_alerts()
    assert row(conn, n)["rings"] == 1
    m = await queue(a, target="Kim")
    await srv.send_alerts()  # the phone rang a moment ago, so not now ...
    assert row(conn, m)["rings"] == 0
    age_alert(conn, m)
    store.set_state(conn, "ring.last", store.now(-timedelta(minutes=10)))
    await srv.send_alerts()  # ... but it is not forgotten
    assert row(conn, m)["rings"] == 1


async def test_a_ring_that_began_a_little_late_does_not_cost_the_next_one(box, conn, monkeypatch):
    srv, a = box
    n = await queue(a)
    await srv.send_alerts()
    age_alert(conn, n)
    clock = [datetime.now(UTC).replace(microsecond=0)]
    waits = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    async def sleep(s):  # the first one wakes too early
        waits.append(s)
        clock[0] += timedelta(seconds=s if len(waits) > 1 else s - 0.01)

    for module in (store, server_module):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    before = store.now(-timedelta(minutes=9, seconds=59))
    store.set_state(conn, "ring.last", before)
    await srv.send_alerts()
    assert row(conn, n)["rings"] == 1 and waits == pytest.approx([1, 0.01])
    gap = datetime.fromisoformat(store.get_state(conn, "ring.last")) - datetime.fromisoformat(before)
    assert gap >= timedelta(minutes=10)  # it waited: one ring in any ten minutes


async def test_a_call_that_is_up_is_never_cut_off_by_ahmad_calling(taking, conn, monkeypatch):
    srv, a, calls = taking
    over = asyncio.Event()

    async def talk(picked):
        picked()
        await over.wait()

    calls.do = talk
    await until(lambda: srv.on_call)
    stopped = calls.stopped
    await srv.stop_listening()
    await srv._call_owner(None)  # "call me", with the owner's own call coming in first
    assert calls.stopped == stopped and srv.on_call and srv.placed == []

    async def free(ids):  # the owner calls while the calendar is being read
        srv.on_call = True
        return True

    srv.on_call = False
    monkeypatch.setattr(srv, "owner_is_free", free)
    n = await queue(a)
    await srv.ring_owner([n])
    assert srv.placed == [] and row(conn, n)["rings"] == 0
    over.set()


# --- a call the owner set for a time -----------------------------------------------------------------------


def call_set(conn, ago=timedelta(0), text="Call: about the dentist."):
    return conn.execute(
        "INSERT INTO reminders(due, text, created, call) VALUES (?,?,?,1)",
        (store.now(-ago), text, store.now(-ago - timedelta(hours=1))),
    ).lastrowid


def held(conn):
    return [r["text"] for r in conn.execute("SELECT text FROM reminders WHERE call=0")]


@pytest.fixture
def timed(taking, monkeypatch):
    srv, a, calls = taking
    texts, placed, outcome = [], [], [callctl.Outcome("owner_hung_up", 5, 1, True)]

    async def send(_s, text):
        texts.append(text)

    async def place(*_a, **kw):
        placed.append((kw["approvals"], kw["why"]))
        return outcome[0]

    monkeypatch.setattr(notify, "send", send)
    monkeypatch.setattr(callctl, "place", place)
    return SimpleNamespace(srv=srv, a=a, calls=calls, texts=texts, placed=placed, outcome=outcome)


async def rung(t):
    t.srv.ring_due()
    await until(lambda: not t.srv.calling and not t.srv.pending)


async def test_a_call_due_rings_once_with_no_window_and_is_not_spoken_as_a_reminder(timed, conn):
    call_set(conn)
    await until(lambda: ringer.lock.locked())
    assert not timed.srv.clients
    await rung(timed)
    await rung(timed)
    ((approvals, why),) = timed.placed
    assert approvals == [] and why[0] == "Hey, it's Ahmad, calling about the dentist."
    assert timed.calls.stopped >= 1 and timed.texts == held(conn) == []
    assert store.get_state(conn, "ring.last") == ""  # approvals keep their own count of rings
    timed.srv.clients.add(object())
    assert await timed.srv.deliver_due() == 0


def repeating_call(conn, ago=timedelta(0)):
    n = call_set(conn, ago)
    conn.execute("UPDATE reminders SET repeat='0123456' WHERE id=?", (n,))
    return n


def still_planned(conn, n):
    r = conn.execute("SELECT * FROM reminders WHERE id=?", (n,)).fetchone()
    soon = store.now() < r["due"] <= store.now(timedelta(days=1))
    return soon and r["call"] == 1 and not (r["delivered"] or r["cancelled"])


async def test_a_call_that_repeats_rings_once_and_is_planned_again(timed, conn):
    n = repeating_call(conn)
    await rung(timed)
    await rung(timed)
    assert len(timed.placed) == 1 and held(conn) == [] and still_planned(conn, n)
    assert conn.execute("SELECT count(*) FROM reminders WHERE delivered IS NOT NULL").fetchone()[0] == 1


async def test_a_crash_right_after_a_repeating_call_is_claimed_leaves_nothing_to_ring(
    timed, conn, monkeypatch
):
    n = repeating_call(conn)
    claim = timed.srv._this_time

    def crash(*args, **kw):
        claim(*args, **kw)
        raise KeyboardInterrupt

    monkeypatch.setattr(timed.srv, "_this_time", crash)
    with pytest.raises(KeyboardInterrupt):
        timed.srv.ring_due()
    monkeypatch.undo()
    assert not conn.execute("SELECT 1 FROM reminders WHERE call=1 AND id != ?", (n,)).fetchall()
    assert still_planned(conn, n)


async def test_a_call_that_repeats_and_was_missed_for_days_is_one_line(timed, conn):
    n = repeating_call(conn, timedelta(days=3, hours=2))
    await rung(timed)
    assert timed.placed == [] and len(held(conn)) == 1 and still_planned(conn, n)


async def test_a_call_that_repeats_goes_on_after_a_halt_or_a_crash_while_it_rang(timed, conn):
    n = repeating_call(conn)
    timed.srv.ring_due()
    timed.a.halt()
    await until(lambda: not timed.srv.calling)
    assert len(held(conn)) == 1 and still_planned(conn, n)
    conn.execute("UPDATE reminders SET delivered=NULL WHERE call=2")  # as a crash leaves it
    timed.srv.recover_calls()
    assert len(held(conn)) == 2 and still_planned(conn, n)


async def test_a_call_nobody_picks_up_sends_one_text_without_the_reason(timed, conn):
    timed.outcome[0] = callctl.Outcome("no_answer", 0, 0, False)
    call_set(conn, text="Call: about the dentist.")
    await rung(timed)
    (sent,) = timed.texts
    assert sent.startswith("I tried to call you at ") and sent.endswith("It's on your laptop.")
    assert "dentist" not in sent


async def test_a_halt_before_the_text_about_a_missed_call_stops_it(timed, conn):
    timed.srv._tell("I tried to call you.")
    store.set_state(conn, "halt", "1")  # before the task takes its first step
    await asyncio.gather(*timed.srv.pending)
    assert timed.texts == []


@pytest.mark.parametrize("busy", ["on_call", "calling"])
async def test_a_call_due_during_another_rings_when_that_is_over(timed, conn, busy):
    setattr(timed.srv, busy, True)
    call_set(conn)
    timed.srv.ring_due()
    assert timed.placed == timed.texts == held(conn) == []
    setattr(timed.srv, busy, False)
    await rung(timed)
    assert len(timed.placed) == 1 and timed.texts == []


async def test_two_calls_due_together_ring_one_after_the_other(timed, conn):
    call_set(conn, text="Call: about the dentist.")
    call_set(conn, text="Call: to wake you up.")
    await rung(timed)
    assert len(timed.placed) == 1
    await rung(timed)
    assert len({why for _, why in timed.placed}) == 2 and timed.texts == []


async def test_a_call_core_ended_during_is_kept_and_not_rung_again(timed, conn):
    n = call_set(conn)
    conn.execute("UPDATE reminders SET call=2 WHERE id=?", (n,))  # as a crash leaves it
    timed.srv.recover_calls()
    timed.srv.recover_calls()
    await rung(timed)
    (kept,) = held(conn)
    assert kept.endswith(", about the dentist.") and timed.placed == timed.texts == []


async def test_a_halt_before_the_call_takes_its_first_step_keeps_it(timed, conn):
    call_set(conn)
    timed.srv.ring_due()
    timed.a.halt()
    await until(lambda: not timed.srv.calling)
    assert timed.placed == [] and len(held(conn)) == 1


@pytest.mark.parametrize(("halted", "times"), [(False, 3), (True, 1)])
async def test_the_text_about_a_missed_call_is_tried_again_but_not_after_a_halt(
    timed, conn, monkeypatch, halted, times
):
    timed.outcome[0] = callctl.Outcome("no_answer", 0, 0, False)
    tries = []

    async def send(_s, text):
        tries.append(text)
        if halted:
            store.set_state(conn, "halt", "1")
        if len(tries) < 3:
            raise notify.Unsent("ConnectError")

    monkeypatch.setattr(notify, "send", send)
    monkeypatch.setattr(server_module, "TELL_AGAIN", (0.01, 0.01))
    call_set(conn)
    await rung(timed)
    assert len(tries) == times and len(held(conn)) == 1


async def test_a_cancelled_call_does_not_ring(timed, conn):
    n = call_set(conn)
    conn.execute("UPDATE reminders SET cancelled=? WHERE id=?", (store.now(), n))
    await rung(timed)
    assert timed.placed == timed.texts == held(conn) == []


async def test_a_halt_hangs_up_a_call_set_for_a_time(timed, conn, monkeypatch):
    started, ended = [], []

    async def place(*_a, **_kw):
        started.append(True)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            ended.append(True)
            raise

    monkeypatch.setattr(callctl, "place", place)
    call_set(conn)
    timed.srv.ring_due()
    await until(lambda: started)
    timed.a.halt()
    await until(lambda: not timed.srv.calling)
    assert ended == [True]


async def test_no_ring_when_the_owner_calls_at_that_moment(timed, conn, monkeypatch):
    async def stop_listening():
        timed.srv.on_call = True

    monkeypatch.setattr(timed.srv, "stop_listening", stop_listening)
    call_set(conn)
    await rung(timed)
    assert timed.placed == [] and len(held(conn)) == len(timed.texts) == 1


async def test_a_call_that_got_stuck_is_told(timed, conn):
    timed.outcome[0] = callctl.Outcome("max_time", 420, 0, True)
    call_set(conn)
    await rung(timed)
    assert len(timed.texts) == 1


async def test_a_call_that_cannot_be_made_is_told_and_kept(timed, conn, monkeypatch):
    monkeypatch.setattr(callctl, "can_answer", lambda _s: False)
    call_set(conn)
    timed.srv.ring_due()
    await until(lambda: timed.texts)
    (kept,) = held(conn)
    assert timed.placed == [] and kept.startswith("I tried to call you at ")
    assert kept.endswith(", about the dentist.")


async def test_no_ring_while_halted_and_a_late_call_is_only_kept_as_missed(timed, conn):
    store.set_state(conn, "halt", "1")
    n = call_set(conn, ago=timedelta(minutes=16))
    await rung(timed)
    assert conn.execute("SELECT delivered FROM reminders WHERE id=?", (n,)).fetchone()[0] is None
    store.set_state(conn, "halt", "0")
    await rung(timed)
    (kept,) = held(conn)
    assert timed.placed == timed.texts == [] and kept.startswith("I missed calling you ")


async def test_a_call_that_breaks_after_it_was_heard_is_told_and_kept_once(timed, conn):
    timed.outcome[0] = callctl.Outcome("child_died", 5, 1, True)
    call_set(conn)
    await rung(timed)
    assert len(timed.texts) == len(held(conn)) == 1
