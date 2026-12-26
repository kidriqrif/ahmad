"""Phone alerts for urgent approvals: who is alerted, how often, and that nothing private or secret leaks."""

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from ahmad.assistant import Assistant
from ahmad.core import doctor, notify, store, win32
from ahmad.core.store import open_store
from ahmad.policy import Action, _load
from ahmad.server import ALERT_MAX, Server

TOKEN = "123456789:AAH_fake-token-0123456789abcdefghijk"  # noqa: S105  (a fake)
CHAT = "987654321"
WITH_BOT = {"telegram_bot_token": SecretStr(TOKEN), "telegram_owner_chat_id": CHAT}


@pytest.fixture
def box(settings, conn, brains):
    """A server with a bot configured, whose pushes are recorded instead of sent."""
    s = settings.model_copy(update=WITH_BOT)
    a = Assistant(s, conn, brains)

    async def handler(act):
        return "sent"

    a.gate.register("message.contact", handler)
    srv = Server(s, conn, a, owner_sid=win32.current_sid())
    srv.pushed = []
    srv.outcome = None  # None: it works; or an exception to raise

    async def fake_push(_settings, urgent=True):
        if srv.outcome:
            raise srv.outcome
        srv.pushed.append(1)

    return srv, fake_push, a


async def queue(a, urgent, target="Sam"):
    out = await a.gate.run(
        Action("message.contact", target=target, summary=f"message {target}", urgent=urgent)
    )
    return out.approval


def row(conn, n):
    return conn.execute("SELECT * FROM approvals WHERE id=?", (n,)).fetchone()


def age_alert(conn, n, minutes):
    conn.execute("UPDATE approvals SET alerted=? WHERE id=?", (store.now(-timedelta(minutes=minutes)), n))


# --- who is alerted and when ---------------------------------------------------------------------------


async def test_an_urgent_approval_alerts_the_phone_once_until_ten_minutes_pass(box, conn, monkeypatch):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    n = await queue(a, urgent=True)
    assert row(conn, n)["urgent"] == 1
    assert await srv.send_alerts() == 1
    assert await srv.send_alerts() == 0  # too soon
    assert len(srv.pushed) == 1 and row(conn, n)["alerts"] == 1
    age_alert(conn, n, 11)
    assert await srv.send_alerts() == 1  # still unanswered: again
    assert len(srv.pushed) == 2
    assert (
        conn.execute(
            "SELECT count(*) FROM audit WHERE kind='message.owner' AND decision='alerted'"
        ).fetchone()[0]
        == 2
    )


async def test_an_approval_that_can_wait_reaches_the_phone_after_three_minutes_at_the_laptop(
    box, conn, monkeypatch
):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    n = await queue(a, urgent=False)
    assert row(conn, n)["urgent"] == 0
    assert await srv.send_alerts() == 0 and srv.pushed == []  # the owner may be right there
    conn.execute("UPDATE approvals SET created=? WHERE id=?", (store.now(-timedelta(minutes=2)), n))
    assert await srv.send_alerts() == 0 and srv.pushed == []
    conn.execute("UPDATE approvals SET created=? WHERE id=?", (store.now(-timedelta(minutes=4)), n))
    assert await srv.send_alerts() == 1 and len(srv.pushed) == 1
    assert await srv.send_alerts() == 0  # then like any alert: once in ten minutes


async def test_a_suggested_video_idea_never_reaches_the_phone(box, conn, monkeypatch):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    out = await a.gate.run(Action("organise.video", target="add", details={"angle": "x"}), suggested=3)
    conn.execute(
        "UPDATE approvals SET created=? WHERE id=?", (store.now(-timedelta(minutes=9)), out.approval)
    )
    assert await srv.send_alerts() == 0 and srv.pushed == []


async def test_one_alert_covers_every_waiting_urgent_approval(box, conn, monkeypatch):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    await queue(a, True, "A")
    await queue(a, True, "B")
    assert await srv.send_alerts() == 2
    assert len(srv.pushed) == 1


async def test_an_answered_approval_stops_the_alerts(box, conn, monkeypatch):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    n = await queue(a, True)
    await srv.send_alerts()
    a.gate.reject(n)
    age_alert(conn, n, 11)
    assert await srv.send_alerts() == 0 and len(srv.pushed) == 1


async def test_it_gives_up_after_the_cap(box, conn, monkeypatch):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    n = await queue(a, True)
    conn.execute(
        "UPDATE approvals SET alerts=?, alerted=? WHERE id=?",
        (ALERT_MAX - 1, store.now(-timedelta(minutes=11)), n),
    )
    assert await srv.send_alerts() == 1  # the last one
    age_alert(conn, n, 11)
    assert await srv.send_alerts() == 0 and len(srv.pushed) == 1
    assert row(conn, n)["decided"] is None  # the approval itself still waits at the laptop


async def test_nothing_is_sent_while_halted_or_without_a_bot(box, conn, monkeypatch, settings):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    await queue(a, True)
    a.halt()
    assert store.is_halted(conn)
    assert await srv.send_alerts() == 0
    store.set_state(conn, "halt", "")  # resumed: only the missing bot can hold it back now
    assert not store.is_halted(conn)
    with_bot, srv.s = srv.s, settings  # no bot token or chat id
    assert await srv.send_alerts() == 0 and srv.pushed == []
    srv.s = with_bot
    assert await srv.send_alerts() == 1 and len(srv.pushed) == 1  # so the guard above was the bot


async def test_a_halt_cancels_an_alert_that_has_not_gone_out(box, conn, monkeypatch):
    srv, _, a = box
    started, release = asyncio.Event(), asyncio.Event()
    sent = []

    async def slow(_settings, urgent=True):
        started.set()
        await release.wait()
        sent.append(1)

    monkeypatch.setattr(notify, "push", slow)
    n = await queue(a, True)
    task = asyncio.create_task(srv.send_alerts())
    await started.wait()
    a.halt()  # while the request is still on its way
    assert await asyncio.wait_for(task, 2) == 0 and sent == []  # a missing cancel times out, not hangs
    assert row(conn, n)["alerts"] == 0 and row(conn, n)["alerted"] is None
    store.set_state(conn, "halt", "")
    release.set()
    assert await srv.send_alerts() == 1 and sent == [1]  # after the resume it goes out


async def test_a_failed_try_counts_and_waits_ten_minutes(box, conn, monkeypatch):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    srv.outcome = notify.Unsent("ConnectError")
    n = await queue(a, True)
    assert await srv.send_alerts() == 1
    assert await srv.send_alerts() == 0  # not every 30 seconds while the network is down
    assert row(conn, n)["alerts"] == 1
    assert conn.execute(
        "SELECT detail FROM audit WHERE decision='failed' AND kind='message.owner'"
    ).fetchone()
    srv.outcome = None
    age_alert(conn, n, 11)
    assert await srv.send_alerts() == 1 and len(srv.pushed) == 1


async def test_a_refusal_is_not_retried(box, conn, monkeypatch):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    srv.outcome = notify.Refused("HTTP 403")
    n = await queue(a, True)
    assert await srv.send_alerts() == 1
    age_alert(conn, n, 11)
    assert await srv.send_alerts() == 0
    assert row(conn, n)["alerts"] == ALERT_MAX


def test_an_old_stored_action_without_the_urgent_flag_still_loads():
    assert _load('{"kind": "message.contact", "target": "Sam"}').urgent is False


def test_a_version_2_database_migrates_with_its_approvals(tmp_path):
    path = tmp_path / "v2.db"
    c = sqlite3.connect(path)
    for m in store.MIGRATIONS[:2]:
        for stmt in store._split(m):
            c.execute(stmt)
    c.execute("PRAGMA user_version=2")
    c.execute(
        "INSERT INTO approvals(kind, action, reason, created, expires) VALUES ('k', '{}', 'r', 'n', 'x')"
    )
    c.commit()
    c.close()
    c = open_store(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == store.VERSION == 9
    r = c.execute("SELECT urgent, alerts, alerted FROM approvals").fetchone()
    assert tuple(r) == (0, 0, None)


# --- the request itself --------------------------------------------------------------------------------


def serve(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(notify.httpx, "AsyncClient", lambda: real(transport=httpx.MockTransport(handler)))


async def test_the_alert_is_one_post_with_fixed_text(settings, monkeypatch):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"ok": True})

    serve(monkeypatch, handler)
    await notify.push(settings.model_copy(update=WITH_BOT))
    (req,) = seen
    assert req.method == "POST" and str(req.url) == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert json.loads(req.content) == {"chat_id": int(CHAT), "text": notify.TEXT}


async def test_an_approval_that_only_waited_is_not_called_urgent(settings, monkeypatch):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content)["text"])
        return httpx.Response(200, json={"ok": True})

    serve(monkeypatch, handler)
    await notify.push(settings.model_copy(update=WITH_BOT), urgent=False)
    assert seen == [notify.CALM_TEXT] and "urgent" not in notify.CALM_TEXT


@pytest.mark.parametrize(
    ("status", "exc"),
    [(429, notify.Unsent), (503, notify.Unsent), (400, notify.Refused), (401, notify.Refused),
     (403, notify.Refused), (404, notify.Refused)],
)  # fmt: skip
async def test_status_codes_decide_whether_to_retry(settings, monkeypatch, status, exc):
    serve(monkeypatch, lambda req: httpx.Response(status))
    with pytest.raises(exc) as e:
        await notify.push(settings.model_copy(update=WITH_BOT))
    assert TOKEN not in str(e.value)


async def test_the_token_never_appears_in_a_network_error(settings, monkeypatch):
    def handler(req):
        raise httpx.ConnectError(f"failed to reach {req.url}")

    serve(monkeypatch, handler)
    with pytest.raises(notify.Unsent) as e:
        await notify.push(settings.model_copy(update=WITH_BOT))
    assert TOKEN not in str(e.value) and "ConnectError" in str(e.value)


async def test_a_plain_http_address_is_refused_before_the_token_is_sent(settings, monkeypatch):
    serve(monkeypatch, lambda req: pytest.fail("nothing may be sent over http"))
    s = settings.model_copy(update={**WITH_BOT, "ahmad_telegram_url": "http://api.telegram.org"})
    with pytest.raises(notify.Refused) as e:
        await notify.push(s)
    assert TOKEN not in str(e.value)


@pytest.mark.parametrize(
    "bad",
    ["", "  ", "123456789", "123456789:short", "abc:AAH_fake-token-0123456789abcdefghijk",
     "123456789:AAH_fake/token-0123456789abcdefghijk", "123456789:AAH_fake?x=1-0123456789abcdefghijk",
     "123456789:AAH fake token 0123456789abcdefghijk", "123456789:" + "a" * 65],
)  # fmt: skip
def test_a_token_that_could_change_the_address_is_not_used(settings, bad):
    assert notify.token_of(settings.model_copy(update={"telegram_bot_token": SecretStr(bad)})) == ""


@pytest.mark.parametrize(
    "bad", ["", " ", "0", "-100123", "12 34", "1/2", "12.5", "abc", "9" * 19, "9" * 21, str(2**63)]
)
def test_a_chat_id_that_is_not_a_private_chat_is_not_used(settings, bad):
    assert notify.chat_of(settings.model_copy(update={"telegram_owner_chat_id": bad})) == ""


async def test_a_missing_chat_id_sends_nothing(settings, monkeypatch):
    serve(monkeypatch, lambda req: pytest.fail("nothing may be sent without a chat id"))
    s = settings.model_copy(update={"telegram_bot_token": SecretStr(TOKEN)})
    with pytest.raises(notify.Refused):
        await notify.push(s)


# --- when an approval is urgent (the owner's rule, decided in code) -----------------------------------


async def paused_reminder(a, conn, *, due, provenance="owner", kind="self.reminder"):
    """Autonomy paused makes every action wait for an okay; that is how a reminder reaches the approvals."""
    store.set_state(conn, "autonomy_paused", "1")
    out = await a.gate.run(Action(kind, details={"due": due}, summary="remind you", provenance=provenance))
    assert out.status == "needs_approval"
    return row(conn, out.approval)["urgent"]


@pytest.mark.parametrize(
    ("due_in", "provenance", "kind", "urgent"),
    [
        (timedelta(hours=1), "owner", "self.reminder", 1),  # due before the approval expires
        (timedelta(hours=11, minutes=59), "owner", "self.reminder", 1),
        (timedelta(hours=13), "owner", "self.reminder", 0),  # would outlast the approval: waits at the laptop
        (timedelta(minutes=-5), "owner", "self.reminder", 0),  # already past
        (
            timedelta(hours=1),
            "untrusted",
            "self.reminder",
            0,
        ),  # something Ahmad read can never buzz the phone
        (timedelta(hours=1), "owner", "message.contact", 0),  # only a due time from a reminder counts
    ],
)
async def test_a_reminder_the_owner_asked_for_is_urgent_only_when_it_is_due_soon(
    box, conn, due_in, provenance, kind, urgent
):
    from datetime import datetime

    _, _, a = box
    due = datetime.now().astimezone() + due_in
    assert await paused_reminder(a, conn, due=due, provenance=provenance, kind=kind) == urgent


async def test_an_untrusted_request_never_alerts_even_if_the_caller_says_urgent(box, conn):
    _, _, a = box
    out = await a.gate.run(
        Action("message.contact", target="Sam", summary="message Sam", urgent=True, provenance="untrusted")
    )
    assert row(conn, out.approval)["urgent"] == 0


# --- doctor --------------------------------------------------------------------------------------------


def test_doctor_checks_the_bot_without_sending_anything(monkeypatch):
    monkeypatch.setattr(notify.httpx, "AsyncClient", lambda: pytest.fail("a check must not send an alert"))
    monkeypatch.setenv("AHMAD_TELEGRAM_URL", "https://api.telegram.org")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", CHAT)
    assert not doctor._telegram().ok
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "")
    assert not doctor._telegram().ok
    monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", CHAT)
    assert doctor._telegram().ok
    monkeypatch.setenv("AHMAD_TELEGRAM_URL", "http://api.telegram.org")
    assert not doctor._telegram().ok
    assert TOKEN not in json.dumps([doctor._telegram().detail, doctor._telegram().fix])


async def test_a_reminder_that_waits_for_a_yes_expires_when_it_is_due(box, conn, monkeypatch):
    srv, fake, a = box
    monkeypatch.setattr(notify, "push", fake)
    store.set_state(conn, "autonomy_paused", "1")
    due = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
    ask = Action("self.reminder", details={"due": due, "text": "Reminder: eat."}, summary="remind you")
    n = (await a.gate.run(ask)).approval
    assert datetime.fromisoformat(row(conn, n)["expires"]) == due
    assert await srv.send_alerts() == 1
    conn.execute("UPDATE approvals SET expires=?, alerted=NULL", (store.now(-timedelta(seconds=1)),))
    assert await srv.send_alerts() == 0 and len(srv.pushed) == 1
