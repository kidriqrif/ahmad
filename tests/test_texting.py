"""Texting Ahmad from Telegram: who counts, what a text can and cannot do, and that nothing private or secret
goes out through Telegram."""

import asyncio
import io
import itertools
import json
import logging
import sys
import time
from datetime import datetime, timedelta

import httpx
import pytest
from conftest import FakeBrain, until
from fakedesktop import FakeDesktop
from pydantic import SecretStr

from ahmad import texting
from ahmad.assistant import (
    CALL_HINT,
    FACT_UNVERIFIED,
    FACTS_FORGOTTEN,
    LAPTOP_NOT_BY_TEXT,
    NAME_FORGOTTEN,
    NAME_UNVERIFIED,
    NOT_VERIFIED,
    YES_UNVERIFIED,
    Assistant,
)
from ahmad.computer import HALTED, Result
from ahmad.core import callmodels, noteproc, notify, pipes, videos, win32
from ahmad.core.store import get_state, is_halted, set_state
from ahmad.hands.service import Hands
from ahmad.policy import Action
from ahmad.server import UNSENT, Server
from ahmad.texting import FIXED, Texting

TOKEN = "123456789:AAH_fake-token-0123456789abcdefghijk"  # noqa: S105  (a fake)
OWNER = 987654321
WITH_BOT = {"telegram_bot_token": SecretStr(TOKEN), "telegram_owner_chat_id": str(OWNER)}
SOMEONE = 555000111


@pytest.fixture
def tx(settings, conn, brains, monkeypatch):
    """Texting with the network replaced: what Telegram would be sent is recorded in tx.sent."""
    s = settings.model_copy(update=WITH_BOT)
    a = Assistant(s, conn, brains)
    srv = Server(s, conn, a, owner_sid=win32.current_sid())
    t = Texting(s, conn, a, srv.hold, srv.call_me)
    t.sent = []

    async def fake_send(_settings, text):
        t.sent.append(text)
        return next(numbers)

    monkeypatch.setattr(notify, "send", fake_send)
    return t


numbers = itertools.count(1)  # Telegram numbers the messages of both sides of a chat in one row


def msg(text="hello", uid=1, **over):
    m = {
        "message_id": next(numbers),
        "chat": {"id": OWNER, "type": "private"},
        "from": {"id": OWNER, "is_bot": False},
        "date": int(time.time()),
        "text": text,
    }
    m.update(over)
    return {"update_id": uid, "message": m}


async def feed(t, *updates, quiet=False):
    await t.handle(list(updates), quiet)
    for e in await asyncio.gather(*t.turns, return_exceptions=True):
        if isinstance(e, Exception):  # not a CancelledError: a halt does that
            raise e


def reminders(conn):
    return [r["text"] for r in conn.execute("SELECT text FROM reminders")]


# --- what a text from the owner can do ------------------------------------------------------------------


async def test_a_plain_question_is_answered_on_telegram(tx):
    await feed(tx, msg("what is the capital of France"))
    assert tx.sent == ["from nim"]


async def test_an_error_while_answering_is_recorded_without_its_words(tx, conn, monkeypatch):
    async def broken(text, **k):
        raise ValueError(f"could not read {text}")
        yield

    monkeypatch.setattr(tx.a, "hear", broken)
    await feed(tx, msg("my secret"))
    ((detail,),) = conn.execute("SELECT detail FROM audit WHERE kind='core.error'").fetchall()
    assert json.loads(detail) == {"error": "ValueError", "where": "text"} and tx.sent == [texting.FAILED]


async def test_a_private_answer_stays_off_telegram(tx, conn):
    tx.a.brains["nim"].reply = "HELD-ANSWER-ABOUT-THE-PIN"
    await feed(tx, msg("what is my bank pin hint"))
    assert tx.sent == [texting.WAITING]
    assert [r for r in reminders(conn) if "HELD-ANSWER-ABOUT-THE-PIN" in r]  # kept for the laptop
    assert not any("HELD-ANSWER" in x for x in tx.sent)


async def test_a_held_answer_cannot_leak_back_out_through_the_reminders(tx, conn):
    """With no frontend connected the held answer sits in the reminders, and reading them back by text must
    not send it to Telegram."""
    tx.a.brains["nim"].reply = "HELD-ANSWER-XYZ"  # no word from the private list, so only the kind guards it
    await feed(tx, msg("what is my bank pin hint", 1))
    tx.sent.clear()
    await feed(tx, msg("what reminders do I have", 2))
    assert tx.sent == [texting.WAITING]
    assert not any("HELD-ANSWER" in x for x in tx.sent)
    await feed(tx, msg("cancel my reminders", 3))
    assert not any("HELD-ANSWER" in x for x in tx.sent)


async def test_what_is_waiting_is_not_sent_to_telegram(tx):
    async def handler(act):
        return "sent"

    tx.a.gate.register("message.contact", handler)
    await tx.a.gate.run(Action("message.contact", target="Dr Lim", summary="message Dr Lim about the biopsy"))
    await feed(tx, msg("what's waiting"))
    assert tx.sent == [texting.WAITING] and not any("Lim" in x for x in tx.sent)


@pytest.mark.parametrize("said", ["start fresh", "are you there", "pause autonomy"])
async def test_fixed_confirmations_are_sent(tx, said):
    await feed(tx, msg(said))
    assert tx.sent and tx.sent[0] != texting.WAITING


async def test_a_yes_by_text_does_not_approve(tx, conn):
    async def handler(act):
        return "sent"

    tx.a.gate.register("message.contact", handler)
    out = await tx.a.gate.run(Action("message.contact", target="Sam", summary="message Sam"))
    tx.a.open_texted = ("approval", out.approval)
    await feed(tx, msg("yes"))
    row = conn.execute("SELECT decided FROM approvals WHERE id=?", (out.approval,)).fetchone()
    assert row["decided"] is None and tx.a.open_texted == ("approval", out.approval)
    assert tx.sent == [FIXED[YES_UNVERIFIED]]


async def test_a_no_by_text_does_decline(tx, conn):
    async def handler(act):
        return "sent"

    tx.a.gate.register("message.contact", handler)
    out = await tx.a.gate.run(Action("message.contact", target="Sam", summary="message Sam"))
    tx.a.open_texted = ("approval", out.approval)
    await feed(tx, msg("no"))
    assert conn.execute("SELECT decided FROM approvals WHERE id=?", (out.approval,)).fetchone()["decided"]


async def test_carry_on_by_text_does_not_resume(tx, conn):
    tx.a.halt()
    await feed(tx, msg("carry on"))
    assert is_halted(conn)
    assert tx.sent == [FIXED[NOT_VERIFIED]]


async def test_a_name_by_text_is_not_saved(tx):
    await feed(tx, msg("my name is Testa"))
    assert tx.sent == [FIXED[NAME_UNVERIFIED]]


async def test_forgetting_the_name_by_text_is_confirmed(tx):
    await feed(tx, msg("forget my name"))
    assert tx.sent == [FIXED[NAME_FORGOTTEN]]


async def test_a_halted_ahmad_says_so_in_phone_words(tx):
    tx.a.halt()
    await feed(tx, msg("what time is it please"))
    assert tx.sent == [FIXED[HALTED]]
    assert "key" not in tx.sent[0] and "carry on" not in tx.sent[0]


async def test_stop_by_text_halts_and_cancels_a_running_turn(tx, conn):
    tx.a.brains["nim"] = FakeBrain(hang=True)
    await tx.handle([msg("what is the capital of France", 1)], False)
    await asyncio.sleep(0.05)
    assert tx.turns  # still working
    await tx.handle([msg("stop everything", 2)], False)
    await asyncio.gather(*tx.turns, return_exceptions=True)
    assert is_halted(conn) and not tx.turns
    assert tx.sent == [texting.STOPPED]  # no answer to the cancelled question


async def test_a_bad_request_gets_an_apology_not_a_crash(tx):
    tx.a.brains["nim"] = FakeBrain(fail=True)
    await feed(tx, msg("what is the capital of France"))
    assert len(tx.sent) == 1  # the brains' own fallback line, or the apology: one reply either way


async def test_a_failed_reply_is_logged_and_does_not_raise(tx, conn, monkeypatch):
    async def down(_s, text):
        raise notify.Unsent("ConnectError")

    monkeypatch.setattr(notify, "send", down)
    await feed(tx, msg("what is the capital of France"))
    row = conn.execute("SELECT detail FROM audit WHERE kind='message.owner' AND decision='failed'").fetchone()
    assert "ConnectError" in row["detail"]


# --- who counts -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "over",
    [
        {"from": {"id": SOMEONE, "is_bot": False}},  # someone else, in the owner's chat
        {"chat": {"id": SOMEONE, "type": "private"}, "from": {"id": SOMEONE, "is_bot": False}},
        {"chat": {"id": -100123, "type": "supergroup"}},  # a group, even with the owner in it
        {"from": {"id": OWNER, "is_bot": True}},
        {"forward_origin": {"type": "user"}},  # not the owner's own words
        {"via_bot": {"id": 1}},
        {"chat": "private"},
        {"from": None},
    ],
)
async def test_only_the_owners_own_private_text_counts(tx, conn, over):
    await feed(tx, msg("STRANGER-WORDS stop everything", **over))
    assert tx.sent == [] and not is_halted(conn)
    assert tx.a.brains["nim"].calls == 0
    assert not any("STRANGER-WORDS" in r["detail"] for r in conn.execute("SELECT detail FROM audit"))


async def test_ignored_messages_are_only_counted(tx, conn):
    await feed(tx, msg("x", 1, **{"from": {"id": SOMEONE, "is_bot": False}}))
    row = conn.execute("SELECT detail FROM audit WHERE kind='telegram.ignored'").fetchone()
    assert json.loads(row["detail"]) == {"count": 1}


async def test_a_stale_text_is_not_acted_on(tx):
    await feed(tx, msg("what is the capital of France", date=int(time.time()) - 3600))
    assert tx.a.brains["nim"].calls == 0
    assert tx.sent == [texting.MISSED]


async def test_the_first_start_says_nothing_about_old_texts(tx):
    await feed(tx, msg("hello", date=int(time.time()) - 3600), quiet=True)
    assert tx.sent == [] and tx.a.brains["nim"].calls == 0


async def test_a_text_without_a_date_is_not_acted_on(tx):
    update = msg("what is the capital of France")
    del update["message"]["date"]
    await feed(tx, update)
    assert tx.a.brains["nim"].calls == 0


@pytest.mark.parametrize(
    ("over", "reply"),
    [
        ({"text": None, "sticker": {}}, texting.NON_TEXT),
        ({"text": None, "photo": [{}]}, texting.NO_FILES),
        ({"text": "x" * (texting.MAX_IN + 1)}, texting.TOO_LONG),
        ({"text": "/start"}, texting.HELLO),
    ],
)
async def test_texts_that_are_not_requests(tx, over, reply):
    update = msg()
    update["message"].update(over)
    if update["message"]["text"] is None:
        del update["message"]["text"]
    await feed(tx, update)
    assert tx.sent == [reply] and tx.a.brains["nim"].calls == 0


# --- not handled twice ------------------------------------------------------------------------------------


async def test_the_next_offset_is_kept_in_the_database(tx, conn, settings):
    await feed(tx, msg("hello", 41), msg("hello again", 42))
    assert get_state(conn, texting.OFFSET) == "43"
    again = Texting(tx.s, conn, tx.a, tx.hold, tx.call)  # a restart
    assert again.offset() == 43


async def test_the_offset_moves_even_for_ignored_and_stale_texts(tx, conn):
    await feed(tx, msg("x", 7, **{"from": {"id": SOMEONE, "is_bot": False}}), msg("y", 8, date=1))
    assert get_state(conn, texting.OFFSET) == "9"


# --- the requests to Telegram ---------------------------------------------------------------------------


async def fetch_with(tx, handler):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        return await tx.fetch(c, 43)


async def test_it_asks_only_for_plain_messages_from_the_stored_offset(tx):
    seen = []

    def handler(req):
        seen.append((req.url.path, json.loads(req.content)))
        return httpx.Response(200, json={"ok": True, "result": [{"update_id": 43}]})

    assert await fetch_with(tx, handler) == [{"update_id": 43}]
    path, body = seen[0]
    assert path.endswith("/getUpdates") and body["offset"] == 43
    assert body["allowed_updates"] == ["message"] and body["timeout"] == texting.LONG_POLL


@pytest.mark.parametrize(
    ("status", "exc"),
    [(409, notify.Unsent), (429, notify.Unsent), (502, notify.Unsent), (401, notify.Refused)],
)
async def test_status_codes_decide_whether_to_wait_or_give_up(tx, status, exc):
    with pytest.raises(exc):
        await fetch_with(tx, lambda req: httpx.Response(status))


async def test_an_unreadable_answer_is_a_failed_try(tx):
    with pytest.raises(notify.Unsent):
        await fetch_with(tx, lambda req: httpx.Response(200, text="not json"))
    with pytest.raises(notify.Unsent):
        await fetch_with(tx, lambda req: httpx.Response(200, json={"ok": True, "result": "no"}))


async def test_the_token_never_appears_in_a_network_error(tx):
    def handler(req):
        raise httpx.ConnectError(f"failed to reach {req.url}")

    with pytest.raises(notify.Unsent) as e:
        await fetch_with(tx, handler)
    assert TOKEN not in str(e.value) and str(e.value) == "ConnectError"


async def test_a_plain_http_address_is_refused_before_the_token_is_sent(tx):
    tx.s = tx.s.model_copy(update={"ahmad_telegram_url": "http://api.telegram.org"})

    def handler(req):
        pytest.fail("the token must not travel in the clear")

    with pytest.raises(notify.Refused):
        await fetch_with(tx, handler)


async def test_the_server_keeps_an_answer_for_the_laptop(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=win32.current_sid())
    srv.hold("the held answer")
    row = conn.execute("SELECT * FROM reminders").fetchone()
    assert row["text"] == "the held answer" and row["delivered"] is None


# --- the laptop -----------------------------------------------------------------------------------------


async def test_a_text_cannot_work_the_laptop_until_the_owner_allows_it(tx):
    await feed(tx, msg("open notepad"))
    assert tx.sent == [LAPTOP_NOT_BY_TEXT]


async def test_a_texted_laptop_task_is_answered_in_full(tx, conn, settings, trusted_phone):
    desktop = FakeDesktop()
    hands = Hands(desktop, {win32.current_sid()})
    async with await pipes.serve(
        settings.ahmad_hands_pipe, hands.on_client, allow=win32.current_sid(), limit=64 * 1024
    ):
        await feed(tx, msg("open notepad"))
    assert tx.sent == ["Opened notepad."] and not reminders(conn)
    assert desktop.log == [("open", r"C:\Windows\notepad.exe")]


async def test_a_trusted_phone_hears_private_answers_whole(tx, conn, monkeypatch, trusted_phone):
    said = "Your bank balance is 1234567890. " * 200

    async def run(*args, **kwargs):
        return Result(said, True, True)

    monkeypatch.setattr(tx.a.computer, "direct", run)
    await feed(tx, msg("click the save button"))
    assert "".join(tx.sent) == said and len(tx.sent) == 2 and not reminders(conn)


async def test_a_trusted_phone_does_what_the_key_does(tx, conn, trusted_phone):
    await feed(tx, msg("stop everything"))
    assert is_halted(conn) and "carry on" in tx.sent[-1]
    await feed(tx, msg("carry on", 2))
    assert not is_halted(conn)
    await feed(tx, msg("my name is Testa", 3), msg("remember that I like tea", 4))
    await feed(tx, msg("what do you know about me", 5))
    assert get_state(conn, "owner.name") == "Testa" and "I like tea" in tx.sent[-1]
    assert not reminders(conn)


async def test_a_yes_from_a_trusted_phone_approves_what_was_asked_there(tx, conn, trusted_phone):
    done = []

    async def handler(act):
        done.append(act.target)
        return "Sent."

    tx.a.gate.register("message.contact", handler)
    await tx.a.gate.run(Action("message.contact", target="Sam", summary="message Sam"))
    await feed(tx, msg("yes"))
    assert done == []  # nothing was asked yet
    await feed(tx, msg("what's waiting", 2))
    assert "message Sam" in tx.sent[-1] and "key" not in tx.sent[-1]
    await feed(tx, msg("yes", 3))
    assert done == ["Sam"] and tx.sent[-1].startswith("Sent.")


async def test_the_owner_can_limit_the_phone_and_only_the_laptop_lifts_it(tx, conn, trusted_phone):
    await feed(tx, msg("stop controlling the laptop by text"))
    await feed(tx, msg("let me control the laptop by text", 2))
    await feed(tx, msg("open notepad", 3))
    assert tx.sent[-2:] == [FIXED[NOT_VERIFIED], LAPTOP_NOT_BY_TEXT]
    assert [x async for x in tx.a.hear("let me control the laptop by text", True)]
    assert tx.a.phone_trusted()


async def test_a_trusted_phone_is_still_only_the_owners_account(tx, conn, trusted_phone):
    theirs = {"id": SOMEONE, "is_bot": False}
    await feed(tx, msg("carry on", **{"from": theirs}), msg("open notepad", 2, forward_date=1))
    assert tx.sent == []


async def test_a_reminder_reaches_a_trusted_phone_with_no_window_open(tx, conn, monkeypatch, trusted_phone):
    srv = tx.hold.__self__
    srv.hold("Stretch.")
    assert await srv.deliver_due() == 1 and tx.sent == ["Stretch."]
    assert await srv.deliver_due() == 0

    async def down(*_):
        raise notify.Unsent("HTTP 500")

    monkeypatch.setattr(notify, "send", down)
    srv.hold("Drink.")
    assert await srv.deliver_due() == 0 and await srv.deliver_due() == 0  # it stays due, and is not hammered
    rows = conn.execute("SELECT count(*) FROM audit WHERE kind='message.owner' AND decision='failed'")
    assert rows.fetchone()[0] == 1


async def test_an_alert_to_a_trusted_phone_says_what_it_is_about(tx, conn, trusted_phone):
    async def handler(act):
        return "Sent."

    tx.a.gate.register("message.contact", handler)
    await tx.a.gate.run(Action("message.contact", target="Sam", summary="message Sam", urgent=True))
    assert await tx.hold.__self__.send_alerts() == 1
    assert "message Sam" in tx.sent[0] and "waiting" not in tx.sent[0]
    await feed(tx, msg("yes"))
    assert tx.sent[-1].startswith("Sent.")


@pytest.fixture
def chat(tx, monkeypatch, trusted_phone):
    tx.down, tx.done = None, []
    works = notify.send

    async def send(s, text):
        if tx.down:
            raise tx.down
        return await works(s, text)

    async def message(act):
        tx.done.append(act.target)
        return "Sent."

    monkeypatch.setattr(notify, "send", send)
    tx.a.gate.register("message.contact", message)
    tx.srv = tx.hold.__self__
    return tx


async def ask_about(t, *names, urgent=False):
    for who in names:
        await t.a.gate.run(Action("message.contact", target=who, summary=f"message {who}", urgent=urgent))


async def test_a_yes_sent_twice_does_not_answer_the_next_question(chat):
    await ask_about(chat, "Sam", "Mia")
    await feed(chat, msg("what's waiting"))
    await feed(chat, msg("yes", 2), msg("yes", 3))  # both sent before he asked about Mia
    assert chat.done == ["Sam"]
    assert chat.sent[-1].startswith(texting.ANSWERED) and "message Mia" in chat.sent[-1]
    await feed(chat, msg("yes", 4))
    assert chat.done == ["Sam", "Mia"]


async def test_a_reply_answers_the_message_it_replies_to(chat):
    await ask_about(chat, "Sam", urgent=True)
    first = msg()["message"]["message_id"] + 1  # the number the alert will get
    await chat.srv.send_alerts()
    await ask_about(chat, "Mia", urgent=True)
    await chat.srv.send_alerts()
    await feed(chat, msg("yes", 1, reply_to_message={"message_id": 1}))  # to something else: asked again
    assert chat.done == [] and "message Mia" in chat.sent[-1]
    await feed(chat, msg("yes", 2, reply_to_message={"message_id": first}))
    assert chat.done == ["Sam"]


async def test_an_okay_to_news_about_a_video_approves_nothing(chat):
    await ask_about(chat, "Sam", urgent=True)
    await chat.srv.send_alerts()
    videos.SENDER.set(chat.srv._send_noted)
    assert await videos.tell(chat.s, "A new video is up.")
    await feed(chat, msg("ok"))
    assert chat.done == [] and chat.sent[-1].startswith(texting.UNSURE)


async def test_an_alert_about_something_answered_meanwhile_is_not_sent(chat):
    await ask_about(chat, "Sam", urgent=True)
    async with chat.a.sending:
        alert = asyncio.create_task(chat.srv.send_alerts())
        await asyncio.sleep(0.01)
        chat.a.gate.reject(1)
    assert await alert == 0 and not chat.sent


async def test_a_yes_answers_the_message_before_it(chat):
    await ask_about(chat, "Sam")
    await feed(chat, msg("what's waiting"))
    first = msg("no", 2)
    await ask_about(chat, "Mia", urgent=True)
    assert await chat.srv.send_alerts() == 1
    second = msg("yes", 3)
    await feed(chat, first, second)  # read late, as after a lost connection
    assert chat.done == ["Mia"] and chat.a.gate.waiting() == []


async def test_an_alert_during_a_slow_answer_can_still_be_answered(chat, monkeypatch):
    await ask_about(chat, "Mia", urgent=True)
    hear, quick = chat.a.hear, []

    async def slow(text, **k):
        if text != "tell me a joke":
            async for line in hear(text, **k):
                yield line
            return
        await chat.srv.send_alerts()
        quick.append(msg("yes", 2))  # to the alert, before the joke is told
        yield "Knock knock."

    monkeypatch.setattr(chat.a, "hear", slow)
    await feed(chat, msg("tell me a joke"))
    await feed(chat, *quick)
    assert chat.sent[-2] == "Knock knock." and chat.done == ["Mia"]


@pytest.mark.parametrize(
    "between",
    [{"text": "a" * 3000}, {"text": None, "photo": []}, {"text": "/start"}, {"date": 1}],
)
async def test_an_okay_after_something_he_could_not_use_approves_nothing(chat, between):
    await ask_about(chat, "Sam")
    await feed(chat, msg("what's waiting"))
    await feed(chat, msg(**{"uid": 2} | between))
    await feed(chat, msg("ok", 3))
    assert chat.done == []


async def test_a_yes_to_an_alert_that_may_not_have_arrived_is_asked_again(chat, conn):
    await ask_about(chat, "Sam", urgent=True)
    chat.down = notify.Unsent("ReadTimeout")
    await chat.srv.send_alerts()
    chat.srv.text_later("Stretch.")
    for _ in range(60):  # an hour without internet
        chat.a.phone_again = 0
        await chat.srv.text_kept()
    chat.down = None
    await feed(chat, msg("yes"))
    assert chat.done == [] and "message Sam" in chat.sent[-1]
    await feed(chat, msg("yes", 2))
    assert chat.done == ["Sam"]


async def test_a_halt_stops_a_text_that_waits_behind_an_alert(chat, conn):
    chat.srv.text_later("Stretch.")
    async with chat.a.sending:
        waiting = asyncio.create_task(chat.srv.text_kept())
        await asyncio.sleep(0)
        chat.a.halt()
    await waiting
    assert not chat.sent and len(chat.srv._untexted()) == 1


async def test_a_phone_limited_while_an_alert_waits_gets_only_the_fixed_text(chat, conn):
    await ask_about(chat, "Sam", urgent=True)
    async with chat.a.sending:
        alert = asyncio.create_task(chat.srv.send_alerts())
        await asyncio.sleep(0.01)
        set_state(conn, "phone.limited", "1")
    await alert
    assert chat.sent == [notify.TEXT]


async def test_a_full_queue_says_that_an_answer_was_dropped(chat, conn):
    chat.srv.text_later(notify.PhoneOnly("Your balance is 5."))
    for i in range(50):
        chat.srv.text_later(f"Line {i}.")
    assert len(chat.srv._untexted()) == 50 and reminders(conn) == [UNSENT]


async def test_a_row_of_the_queue_from_an_older_version_still_goes(chat, conn):
    set_state(conn, "phone.untexted", json.dumps([["2026-01-01T00:00:00+00:00", "Stretch."]]))
    await chat.srv.text_kept()
    assert chat.sent[0].endswith("Stretch.") and chat.srv._untexted() == []


async def test_a_reminder_with_a_key_in_it_is_not_taken_as_partly_sent(chat, conn):
    chat.srv.hold("The key is nvapi-" + "a1b2" * 10)
    chat.down = notify.Unsent("HTTP 500")
    assert await chat.srv.deliver_due() == 0 and chat.srv._untexted() == []


@pytest.mark.parametrize("said", ["yes", "no"])
async def test_an_answer_that_waits_while_the_phone_is_limited_settles_nothing(chat, conn, said):
    await ask_about(chat, "Sam")
    await feed(chat, msg("what's waiting"))
    async with chat.a.sending:
        turn = asyncio.create_task(feed(chat, msg(said, 2)))
        await asyncio.sleep(0.01)
        set_state(conn, "phone.limited", "1")
    await turn
    assert chat.done == [] and chat.a.gate.waiting() == [1]


async def test_a_refused_answer_waits_before_it_is_tried_again(chat):
    chat.down = notify.Refused("HTTP 403")
    await feed(chat, msg("what is the capital of France"))
    chat.down = None
    await chat.srv.text_kept()
    assert not chat.sent and len(chat.srv._untexted()) == 1
    await feed(chat, msg("hello", 2))
    await chat.srv.text_kept()
    assert chat.sent[-1].startswith("Answer to your text: ")


async def test_a_timeout_does_not_cut_the_pause_after_a_refusal(chat):
    chat.a.pause_phone(notify.Refused("HTTP 403"))
    chat.a.pause_phone(notify.Unsent("HTTP 500"))
    assert chat.a.phone_again - time.monotonic() > 3000


async def test_a_yes_to_an_answer_that_may_not_have_arrived_is_asked_again(chat):
    await ask_about(chat, "Sam")
    chat.down = notify.Unsent("ReadTimeout")
    await feed(chat, msg("what's waiting"))
    chat.down = None
    await feed(chat, msg("yes", 2))
    assert chat.done == [] and chat.sent[-1].startswith(texting.UNSURE) and "message Sam" in chat.sent[-1]


async def test_a_skipped_blank_part_does_not_count_as_sent(chat):
    chat.down = notify.Unsent("HTTP 500")
    with pytest.raises(notify.Unsent) as e:
        await notify.send_all(chat.s, " " * notify.MAX_TEXT + "Stretch.")
    assert not e.value.some and e.value.rest == "Stretch."


async def test_a_text_full_of_emoji_is_cut_to_what_telegram_takes(chat):
    await notify.send_all(chat.s, "\U0001f600" * 5000 + " " * 2000)
    assert "".join(chat.sent) == "\U0001f600" * 5000 + " " * 1000
    assert all(len(x.encode("utf-16-le")) // 2 <= 4096 for x in chat.sent)


async def test_only_the_rest_of_a_long_text_is_sent_again(chat, monkeypatch):
    works, parts = notify.send, []

    async def second_fails(s, text):
        parts.append(text)
        if len(parts) == 2:
            raise notify.Unsent("HTTP 500")
        return await works(s, text)

    monkeypatch.setattr(notify, "send", second_fails)
    chat.srv.hold("a" * notify.MAX_TEXT + "b")
    assert await chat.srv.deliver_due() == 1
    chat.a.phone_again = 0
    await chat.srv.text_kept()
    assert [len(x) for x in chat.sent] == [notify.MAX_TEXT, 1]


@pytest.mark.parametrize("why", ["limited", "queue full", "refused"])
async def test_the_rest_of_a_text_that_can_no_longer_go_is_said_at_the_laptop(
    chat, monkeypatch, laptop_says, why
):
    works, parts = notify.send, []

    async def only_first(s, text):
        parts.append(text)
        if len(parts) > 1:
            raise notify.Unsent("HTTP 500" if len(parts) == 2 else "HTTP 400")
        return await works(s, text)

    monkeypatch.setattr(notify, "send", only_first)
    chat.srv.hold("a" * notify.MAX_TEXT + "b")
    assert await chat.srv.deliver_due() == 1 and laptop_says == []
    if why == "limited":
        set_state(chat.conn, "phone.limited", "1")
        await chat.srv.text_kept()
    elif why == "refused":
        chat.a.phone_again = 0
        await chat.srv.text_kept()
    else:
        for i in range(50):
            chat.srv.text_later(f"Line {i}.")
    await chat.srv.deliver_due()
    assert laptop_says == ["The rest of what I texted you: b"]


async def test_a_yes_waits_for_an_alert_that_is_on_its_way(chat, monkeypatch):
    await ask_about(chat, "Sam")
    await feed(chat, msg("what's waiting"))
    await chat.a.gate.run(Action("message.contact", target="Mia", summary="message Mia", urgent=True))
    chat.conn.execute("UPDATE approvals SET alerts=99 WHERE id=1")  # only Mia's is alerted
    there, answered = asyncio.Event(), asyncio.Event()
    works = notify.send

    async def slow(s, text):
        number = await works(s, text)
        there.set()
        await answered.wait()
        return number

    monkeypatch.setattr(notify, "send", slow)
    alert = asyncio.create_task(chat.srv.send_alerts())
    await there.wait()
    turn = asyncio.create_task(feed(chat, msg("yes", 2)))
    await asyncio.sleep(0.05)
    assert chat.done == []
    answered.set()
    await asyncio.gather(alert, turn)
    assert chat.done == ["Mia"]


async def test_an_okay_to_a_reminder_does_not_approve_an_older_request(chat):
    await ask_about(chat, "Sam")
    await feed(chat, msg("what's waiting"))
    chat.srv.hold("Stretch.")
    await chat.srv.deliver_due()
    await feed(chat, msg("ok", 2))
    assert chat.done == [] and chat.sent[-1].startswith(texting.UNSURE) and "message Sam" in chat.sent[-1]
    await feed(chat, msg("yes", 3))
    assert chat.done == ["Sam"]


async def test_an_answer_telegram_did_not_take_is_texted_later(chat, conn):
    await ask_about(chat, "Sam")
    chat.down = notify.Unsent("HTTP 500")
    await feed(chat, msg("what's waiting"))
    assert not reminders(conn)  # the laptop does not say it
    await chat.srv.text_kept()
    assert not chat.sent
    chat.down, chat.a.phone_again = None, 0
    await chat.srv.text_kept()
    (late,) = chat.sent
    assert late.startswith("Answer to your text: ") and late.endswith(texting.ASK_FIRST)
    await chat.srv.text_kept()
    assert len(chat.sent) == 1


async def test_what_the_laptop_said_is_texted_later_and_not_said_twice(chat, monkeypatch):
    said = []

    async def frontend(_writer, m):
        said.append(m["text"])
        return True

    monkeypatch.setattr(chat.srv, "send", frontend)
    chat.srv.clients.add(object())
    chat.down = notify.Unsent("HTTP 500")
    chat.srv.hold("Stretch.")
    chat.srv.hold("Drink.")
    assert await chat.srv.deliver_due() == 2 and await chat.srv.deliver_due() == 0
    await chat.srv.text_kept()
    chat.down, chat.a.phone_again = None, 0
    kept = chat.srv._untexted()
    kept[0][0] = "2026-01-01T00:00:00+00:00"
    set_state(chat.conn, "phone.untexted", json.dumps(kept))
    await chat.srv.text_kept()
    assert said == ["Stretch.", "Drink."]
    assert chat.sent[0].startswith("This was for you ") and chat.sent[0].endswith(": Stretch.")
    assert chat.sent[1:] == ["Drink."] and chat.srv._untexted() == []


async def test_a_refusal_by_telegram_is_not_hammered(chat, conn):
    chat.down = notify.Refused("HTTP 403")
    chat.srv.hold("Stretch.")
    for _ in range(3):
        assert await chat.srv.deliver_due() == 0
    assert chat.a.phone_again - time.monotonic() > 3000 and reminders(conn) == ["Stretch."]
    chat.a.phone_again = 0
    await chat.srv.deliver_due()
    rows = conn.execute("SELECT count(*) FROM audit WHERE kind='message.owner' AND decision='failed'")
    assert rows.fetchone()[0] == 1


async def test_what_waits_for_the_phone_survives_a_refusal(chat, conn):
    chat.srv.hold(notify.PhoneOnly("Your balance is 5."))
    chat.down = notify.Refused("HTTP 403")
    await chat.srv.text_kept()
    chat.down = None
    await feed(chat, msg("hello"))  # the owner writes: the chat works again
    await chat.srv.text_kept()
    assert chat.sent[-1] == "Your balance is 5." and not reminders(conn)


@pytest.mark.parametrize("limited", [False, True])
async def test_an_answer_the_phone_cannot_get_leaves_a_line_at_the_laptop(chat, conn, monkeypatch, limited):
    chat.srv.hold(notify.PhoneOnly("Your balance is 5."))
    chat.srv.text_later("Stretch.")
    if limited:
        set_state(conn, "phone.limited", "1")
        await chat.srv.text_kept()
        assert chat.srv._untexted() == []
    else:
        works = notify.send

        async def send(s, text):
            if "balance" in text:
                raise notify.Refused("HTTP 400")  # this message, so the next one still goes
            return await works(s, text)

        monkeypatch.setattr(notify, "send", send)
        await chat.srv.text_kept()
    assert reminders(conn) == [UNSENT] and chat.sent == ([] if limited else ["Stretch."])


async def test_a_key_is_hidden_even_where_a_long_text_is_cut(chat):
    key = "nvapi-" + "a1b2" * 10
    await notify.send_all(chat.s, "x" * (notify.MAX_TEXT - 12) + " " + key + " end")
    assert len(chat.sent) == 2 and "nvapi" not in "".join(chat.sent) and "".join(chat.sent).endswith(" end")


async def test_a_page_can_be_opened_from_the_phone(chat, monkeypatch):
    shown = []

    async def frontend(_writer, m):
        shown.append(m)
        return True

    monkeypatch.setattr(chat.srv, "send", frontend)
    await feed(chat, msg("show the dashboard"))
    assert "No Ahmad window" in chat.sent[-1]
    chat.srv.clients.add(object())
    await feed(chat, msg("show the dashboard", 2), msg("show my reminders", 3))
    await asyncio.sleep(0)
    assert [m["what"] for m in shown] == ["dashboard", "reminders"]
    assert chat.sent[-2] == "Opening the dashboard."
    assert chat.sent[-1].startswith("Opening your reminders. ") and len(chat.sent[-1]) > 30


async def test_reminders_that_need_an_okay_can_be_approved_by_text(chat, conn):
    set_state(conn, "autonomy_paused", "1")
    await feed(chat, msg("show my reminders"))
    assert "What do you say?" in chat.sent[-1]
    await feed(chat, msg("yes", 2))
    assert chat.a.gate.waiting() == [] and "I want to" not in chat.sent[-1]


async def test_a_question_whose_number_is_unknown_is_not_open(chat, monkeypatch):
    async def unnumbered(_s, text):
        chat.sent.append(text)
        return 0

    await ask_about(chat, "Sam", urgent=True)
    monkeypatch.setattr(notify, "send", unnumbered)
    await feed(chat, msg("what's waiting"))
    await feed(chat, msg("yes", 2))
    assert chat.done == []
    await chat.srv.send_alerts()
    await feed(chat, msg("yes", 3))
    assert chat.done == [] and chat.sent[-1].startswith(texting.UNSURE)


async def test_a_trusted_text_counts_as_the_owner_being_there(chat):
    await feed(chat, msg("what is the capital of France"))
    assert chat.a.phone_seen is not None


async def test_a_call_me_text_counts_as_the_owner_being_at_the_phone(chat, laptop_says):
    chat.srv.touched(win32.ticks() - 5000)
    assert chat.srv.here()
    await feed(chat, msg("call me"))
    assert not chat.srv.here()


async def test_a_text_that_waited_does_not_take_the_owner_away_from_the_laptop(chat, laptop_says):
    chat.srv.touched(win32.ticks() - 5000)
    async for _ in chat.a.hear("what time is it", False, texted=True):  # its turn comes
        pass
    assert chat.srv.here()
    async for _ in chat.a.hear("what time is it", False, call=True):
        pass
    assert not chat.srv.here()


async def test_a_long_piece_for_laree_is_texted_whole(chat, monkeypatch):
    piece = "A post about running. " * 400

    async def team(*_a, **_k):
        return "I've written it.", piece, "whole", "post.md", "claude"

    async def material(*_a):
        return "documents"

    monkeypatch.setattr(chat.a, "_as_team", team)
    monkeypatch.setattr(chat.a.skills.laree, "material", material)
    await feed(chat, msg("write a long post for Laree"))
    assert "".join(chat.sent).endswith(piece)
    trace = {"call": object()}
    said = [x async for x in chat.a.hear("write a long post for Laree", False, trace=trace, call=True)]
    assert trace["piece"] == piece and said[-1].endswith("I'll text it to you too.")


async def test_a_call_counts_as_the_key_too(tx, conn, trusted_phone):
    set_state(conn, "autonomy_paused", "1")
    assert [x async for x in tx.a.hear("resume autonomy", False, call=True)] != [NOT_VERIFIED]
    assert get_state(conn, "autonomy_paused") == "0"


async def test_facts_by_text_are_not_taken_but_can_be_dropped(tx):
    await feed(tx, msg("remember that I like tea"))
    await feed(tx, msg("forget everything about me"))
    assert tx.sent == [FIXED[FACT_UNVERIFIED], FIXED[FACTS_FORGOTTEN]]


async def test_a_yes_at_the_laptop_never_answers_what_a_text_asked(tx):
    ran = []

    async def message(act):
        ran.append(act.target)
        return "Sent."

    tx.a.gate.register("message.contact", message)
    a, b = [
        (await tx.a.gate.run(Action("message.contact", target=who, summary=f"message {who}"))).approval
        for who in ("Sam", "Mia")
    ]
    tx.a.open = ("approval", a)  # the laptop asked about Sam
    tx.a.open_texted = ("approval", b)
    await feed(tx, msg("what is the capital of France"))
    assert tx.a.open == ("approval", a)  # a text never closes the laptop's question
    await feed(tx, msg("what's waiting", 2))
    [x async for x in tx.a.hear("yes", True)]
    assert ran == ["Sam"] and tx.a.gate.waiting() == [b]


async def test_a_texted_question_about_a_saved_fact_is_left_for_the_laptop(tx):
    set_state(tx.conn, "owner.facts", json.dumps(["I work at Acme"]))
    await feed(tx, msg("where do I work"))
    assert tx.sent == [FIXED[FACT_UNVERIFIED]]


async def test_a_held_question_says_how_to_answer_it_at_the_laptop(tx, conn):
    async def undo(_may):
        return await tx.a.gate.run(Action("message.contact", target="Sam", summary="message Sam"))

    tx.a.gate.register("message.contact", lambda act: None)
    tx.a.gate.undo = undo
    await feed(tx, msg("undo that"))
    assert tx.sent == [texting.WAITING]
    assert [r for r in reminders(conn) if r.endswith(texting.ASK_THERE)]


async def test_a_question_sent_by_text_says_how_to_answer_it_at_the_laptop(tx, monkeypatch):
    async def idea(override, texted, call, trace):
        trace["private"] = False
        tx.a.open_texted = ("approval", 1)
        yield "I need your okay."

    monkeypatch.setattr(tx.a, "_angle", idea)
    await feed(tx, msg("suggest a video angle"))
    assert tx.sent == [f"I need your okay.\n{texting.ASK_THERE}"]


# --- "call me" --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "call me",
        "Call me please!",
        "/call",
        "Ahmad, can you call me now?",
        "pls call me",
        "can u call me lah",
        "hey call me",
        "call me on tele",
        "i want you to call me",
        "call me rn bro",
        "Give me a call",
        "ring me",
        "trigger a call",
        "Call me \U0001f4de",
        "call me again",
    ],
)
async def test_call_me_starts_a_call_and_asks_no_brain(tx, text):
    calls = []
    tx.call = lambda say: calls.append(say) or texting.CALLING
    tx.a.open_texted = ("approval", 1)
    await feed(tx, msg(text))
    assert len(calls) == 1 and tx.sent == [texting.CALLING] and tx.a.open_texted is None


@pytest.mark.parametrize(
    "text",
    [
        "call me a taxi",
        "remind me to call mum",
        "don't call me",
        "who called",
        "call me at 5",
        "call me later",
        "why did you call me",
        "call me Mat",
        "can i call you",
        "did you call me",
        "you can call the bank",
    ],
)
async def test_other_words_about_calling_start_no_call(tx, text):
    tx.call = lambda _say: pytest.fail("no call was asked for")
    await feed(tx, msg(text))
    assert texting.CALLING not in tx.sent


async def test_a_wording_that_is_missed_is_answered_with_what_to_type(tx, monkeypatch):
    """Only a text is told so: the brain would otherwise claim to call, or that it cannot."""
    prompts = []

    async def think(_chain, _msgs, system=None, facts=False, heard=None):
        prompts.append(system)
        return "ok", "nim"

    monkeypatch.setattr(tx.a, "think", think)
    await feed(tx, msg("i would love to hear your voice on the phone"))
    async for _ in tx.a.hear("i would love to hear your voice", verified=False, call=True):
        pass
    assert [CALL_HINT in p for p in prompts] == [True, False]


async def test_a_stop_behind_call_me_does_not_wait_for_the_answer_to_go_out(tx, conn, monkeypatch):
    slow = asyncio.Event()

    async def send(_s, text):
        if text == texting.CALLING:
            await slow.wait()

    monkeypatch.setattr(notify, "send", send)
    tx.call = lambda _say: texting.CALLING
    await asyncio.wait_for(tx.handle([msg("call me", 1), msg("stop everything", 2)]), 5)
    assert is_halted(conn)
    slow.set()


async def test_someone_else_cannot_make_ahmad_call(tx):
    tx.call = lambda _say: pytest.fail("not the owner")
    await feed(tx, msg("call me", **{"from": {"id": SOMEONE, "is_bot": False}}))
    assert tx.sent == []


async def test_call_me_says_so_when_calls_are_off_or_ahmad_is_stopped(tx, conn):
    await feed(tx, msg("call me", 1))
    set_state(conn, "halt", "1")
    await feed(tx, msg("call me", 2))
    assert tx.sent == [texting.CANT_CALL, FIXED[HALTED]]


# --- voice notes ------------------------------------------------------------------------------------------


def note(uid=1, **over):
    update = msg(uid=uid, voice={"file_id": "F1", "duration": 4, "file_size": 9, **over})
    del update["message"]["text"]
    return update


@pytest.fixture
def ears(tx, monkeypatch):
    """A voice note set up with no speech model and no network: ears.says is what gets "heard"."""
    folder = tx.s.models_dir / callmodels.WHISPER_DIR
    folder.mkdir(parents=True, exist_ok=True)
    for name in callmodels.WHISPER_FILES:
        (folder / name).write_bytes(b"x")

    class Ears:
        says = "what is the capital of France"
        audio = b"OggS-audio"
        path = "voice/file_1.oga"
        size = 9
        got: list = []
        asked: list = []
        gate = asyncio.Event()

    Ears.got, Ears.asked, Ears.gate = [], [], asyncio.Event()
    Ears.gate.set()

    def telegram(req):
        Ears.asked.append(req.url.path)
        if req.url.path.endswith("/getFile"):
            return httpx.Response(
                200, json={"ok": True, "result": {"file_path": Ears.path, "file_size": Ears.size}}
            )
        return httpx.Response(200, content=Ears.audio)

    async def hear(_folder, audio):
        Ears.got.append(audio)
        await Ears.gate.wait()
        return {"text": Ears.says}

    tx.transport = httpx.MockTransport(telegram)
    monkeypatch.setattr(texting, "transcribe", hear)
    monkeypatch.setattr(texting.importlib.util, "find_spec", lambda _name: True)
    return Ears


def audit_text(conn):
    return " ".join(r["detail"] for r in conn.execute("SELECT detail FROM audit"))


async def test_a_voice_note_is_handled_like_that_text(tx, conn, ears):
    ears.says = "remember that my HEARD-WORD is blue"
    await feed(tx, note())
    assert ears.got == [ears.audio]
    assert ears.asked == [f"/bot{TOKEN}/getFile", f"/file/bot{TOKEN}/voice/file_1.oga"]
    assert tx.sent == [FIXED[FACT_UNVERIFIED]]  # an unverified turn, and nothing echoed
    assert "HEARD-WORD" not in audit_text(conn) and f'"chars": {len(ears.says)}' in audit_text(conn)


async def test_a_spoken_stop_halts_and_call_me_rings(tx, conn, ears):
    calls = []
    tx.call = lambda say: calls.append(say) or texting.CALLING
    ears.says = "Call me, please."
    await feed(tx, note(1))
    ears.says = "Stop everything."
    await feed(tx, note(2))
    assert len(calls) == 1 and is_halted(conn)
    assert tx.sent == [texting.CALLING, texting.STOPPED]


async def test_a_typed_stop_cancels_a_note_being_worked_on(tx, conn, ears):
    ears.gate.clear()
    await tx.handle([note(1)])
    await until(lambda: ears.got)  # being worked on
    await asyncio.wait_for(tx.handle([msg("stop everything", 2)]), 5)
    await asyncio.gather(*tx.turns, return_exceptions=True)
    assert is_halted(conn) and not tx.turns and tx.sent == [texting.STOPPED]


async def test_notes_and_texts_are_answered_in_the_order_they_came(tx, ears):
    ears.gate.clear()
    ears.says = "what is my bank pin hint"  # held for the laptop
    await tx.handle([note(1), msg("are you there", 2)])
    await asyncio.sleep(0.05)
    assert tx.sent == []  # the text waits for the note in front of it
    ears.gate.set()
    await asyncio.gather(*tx.turns)
    assert tx.sent[0] == texting.WAITING and len(tx.sent) == 2


@pytest.mark.parametrize("over", [{"duration": 121}, {"file_size": noteproc.MAX_BYTES + 1}])
async def test_a_note_that_says_it_is_too_big_is_not_downloaded(tx, ears, over):
    await feed(tx, note(**over))
    assert tx.sent == [texting.NOTE_TOO_LONG] and ears.asked == [] and ears.got == []


async def test_a_note_that_turns_out_too_big_is_not_heard(tx, ears):
    ears.audio = b"x" * (noteproc.MAX_BYTES + 1)
    await feed(tx, note())
    assert tx.sent == [texting.NOTE_TOO_LONG] and ears.got == []


async def test_a_note_with_more_words_than_a_text_may_have_is_refused(tx, ears):
    ears.says = "x" * (texting.MAX_IN + 1)
    await feed(tx, note())
    assert tx.sent == [texting.TOO_LONG]


async def test_a_note_without_the_speech_model_says_so(tx, ears):
    (tx.s.models_dir / callmodels.WHISPER_DIR / "model.bin").unlink()
    await feed(tx, note())
    assert tx.sent == [texting.NOTES_NOT_SET_UP] and ears.asked == []


async def test_a_note_with_no_words_is_asked_for_again(tx, ears):
    ears.says = ""
    await feed(tx, note())
    assert tx.sent == [texting.NOT_UNDERSTOOD] and tx.a.brains["nim"].calls == 0


@pytest.mark.parametrize("bad", ["../secret", "a?x=1", "https://elsewhere/x", "//host/x", "a" * 5000])
async def test_a_strange_file_path_is_never_put_into_an_address(tx, ears, bad):
    ears.path = bad
    await feed(tx, note())
    assert tx.sent == [texting.FAILED] and len(ears.asked) == 1


async def test_a_failed_download_logs_no_address(tx, conn, ears):
    def down(req):
        raise httpx.ConnectError(f"failed to reach {req.url}")

    tx.transport = httpx.MockTransport(down)
    await feed(tx, note())
    assert tx.sent == [texting.FAILED]
    assert TOKEN not in audit_text(conn) and "Unsent" in audit_text(conn)


async def test_the_note_child_gets_the_audio_on_stdin_and_answers_one_line(tmp_path, monkeypatch):
    code = "import sys,json; print('noise'); print(json.dumps({'text': sys.stdin.buffer.read().decode()}))"
    monkeypatch.setattr(texting, "_note_command", lambda _f: [sys.executable, "-c", code])
    assert await texting.transcribe(tmp_path, b"hello") == {"text": "hello"}


async def test_a_note_child_that_takes_too_long_is_killed(tmp_path, monkeypatch):
    started = []
    real = asyncio.create_subprocess_exec

    async def spawn(*a, **k):
        started.append(await real(*a, **k))
        return started[0]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(
        texting, "_note_command", lambda _f: [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    monkeypatch.setattr(texting, "NOTE_SECONDS", 0.2)
    with pytest.raises(TimeoutError):
        await texting.transcribe(tmp_path, b"")
    assert await asyncio.wait_for(started[0].wait(), 5) != 0


def opus(seconds):
    """A silent Ogg/Opus file, which is what a Telegram voice note is."""
    av = pytest.importorskip("av")
    out = io.BytesIO()
    with av.open(out, "w", format="ogg") as container:
        stream = container.add_stream("libopus", rate=48000, layout="mono")
        for _ in range(int(seconds * 50)):  # 20 ms frames
            frame = av.AudioFrame(format="s16", layout="mono", samples=960)
            frame.planes[0].update(bytes(1920))
            frame.sample_rate = 48000
            container.mux(stream.encode(frame))
        container.mux(stream.encode(None))
    return out.getvalue()


def test_the_child_decodes_checks_the_real_length_and_takes_rubbish_as_no_words(tmp_path, monkeypatch):
    pytest.importorskip("faster_whisper")
    from ahmad.voice import speech

    class Ears:
        def __init__(self, _folder):
            pass

        def transcribe(self, audio, _hint):
            return f"{len(audio)} samples"

    monkeypatch.setattr(speech, "Ears", Ears)
    heard = noteproc.hear(tmp_path, opus(2))["text"]
    assert abs(int(heard.split()[0]) - 2 * noteproc.RATE) < noteproc.RATE // 10
    assert noteproc.hear(tmp_path, opus(122)) == {"error": "long"}
    assert noteproc.hear(tmp_path, b"not audio") == {"text": ""}


async def test_a_note_telegram_says_is_too_big_is_not_fetched(tx, ears):
    ears.size = noteproc.MAX_BYTES + 1
    await feed(tx, note())
    assert tx.sent == [texting.NOTE_TOO_LONG] and len(ears.asked) == 1


async def test_the_request_log_never_holds_the_token(tx, ears, caplog):
    caplog.set_level(logging.DEBUG)
    await feed(tx, note())
    assert TOKEN not in caplog.text


async def test_a_text_that_waited_counts_from_when_it_was_sent(tx, conn):
    sent = int(time.time()) - 300
    await feed(tx, msg("remind me in 20 minutes to eat", date=sent))
    [due] = [r["due"] for r in conn.execute("SELECT due FROM reminders WHERE text='Reminder: eat.'")]
    assert datetime.fromisoformat(due).timestamp() == sent + 1200


# ---- one place for each message (the owner, 2026-12-31: not at the laptop and by text as well) ----


@pytest.fixture
def laptop_says(chat, monkeypatch):
    said = []

    async def frontend(_writer, m):
        said.append(m["text"])
        return True

    monkeypatch.setattr(chat.srv, "send", frontend)
    chat.srv.clients.add(object())
    return said


async def test_what_is_said_at_the_laptop_is_not_texted_too(chat, laptop_says):
    chat.srv.touched(win32.ticks() - 5000)
    chat.srv.hold("Good morning.")
    assert await chat.srv.deliver_due() == 1
    await chat.srv.text_kept()
    assert laptop_says == ["Good morning."] and chat.sent == []


@pytest.mark.parametrize("where", ["left the laptop", "never there", "texted since"])
async def test_away_from_the_laptop_it_is_only_texted(chat, laptop_says, where):
    if where == "left the laptop":
        chat.srv.touched(win32.ticks() - 600000)
    elif where == "texted since":
        chat.srv.touched(win32.ticks() - 5000)
        await feed(chat, msg("what time is it"))
        chat.sent.clear()
    chat.srv.hold("Good morning.")
    assert await chat.srv.deliver_due() == 1
    await chat.srv.text_kept()
    assert laptop_says == [] and chat.sent == ["Good morning."]


async def test_what_ahmad_clicks_himself_is_not_the_owner_at_the_laptop(chat, laptop_says):
    chat.a.computer.ended = his = win32.ticks() - 5000
    chat.srv.touched(his & 0xFFFFFFFF)  # his last key, told late
    assert not chat.srv.here()
    chat.a.computer.pressing = True
    chat.srv.touched(win32.ticks())
    assert not chat.srv.here()
    chat.a.computer.pressing = False
    async with chat.a.computer.lock:  # he works on the phone meanwhile
        chat.srv.touched((his + 1) & 0xFFFFFFFF)  # the owner, right after him
    assert chat.srv.here()


async def test_a_question_put_at_the_laptop_is_not_texted_while_the_owner_is_there(chat, laptop_says, conn):
    out = await chat.a.gate.run(Action("message.contact", target="Ben", summary="message Ben"))
    conn.execute("UPDATE approvals SET urgent=1")
    chat.srv.touched(win32.ticks() - 5000)
    chat.a._ask(out.approval, False, None, False)
    assert await chat.srv.send_alerts() == 0
    chat.srv.used -= timedelta(minutes=5)  # they left without answering
    assert await chat.srv.send_alerts() == 1


async def test_a_question_that_was_not_put_at_the_laptop_is_texted_all_the_same(chat, laptop_says, conn):
    await chat.a.gate.run(Action("message.contact", target="Ben", summary="message Ben"))
    conn.execute("UPDATE approvals SET urgent=1")
    chat.srv.touched(win32.ticks() - 5000)
    assert await chat.srv.send_alerts() == 1


async def test_a_clock_set_back_does_not_put_the_owner_at_the_laptop(chat, laptop_says):
    ahead = datetime.now().astimezone() + timedelta(hours=5)
    chat.srv.used = chat.a.phone_seen = ahead
    assert not chat.srv.here()
    chat.srv.touched(win32.ticks() - 1000)
    assert chat.srv.here()


async def test_an_alert_on_its_way_stays_when_the_owner_sits_down(chat, laptop_says, conn):
    out = await chat.a.gate.run(Action("message.contact", target="Ben", summary="message Ben"))
    conn.execute("UPDATE approvals SET urgent=1")
    chat.a._ask(out.approval, False, None, False)
    async with chat.a.sending:
        alert = asyncio.create_task(chat.srv.send_alerts())
        await asyncio.sleep(0.01)
        chat.srv.touched(win32.ticks() - 1000)
    assert await alert == 0 and chat.sent == []
    await chat.srv.ring_owner([out.approval])
    assert conn.execute("SELECT alerts, rings FROM approvals").fetchone()[:] == (0, 0)


async def test_only_what_was_texted_counts_as_a_try(chat, laptop_says, conn):
    here, away = [
        (await chat.a.gate.run(Action("message.contact", target=n, summary=f"message {n}"))).approval
        for n in ("Ben", "Ann")
    ]
    conn.execute("UPDATE approvals SET urgent=1")
    chat.a._ask(here, False, None, False)
    async with chat.a.sending:
        alert = asyncio.create_task(chat.srv.send_alerts())
        await asyncio.sleep(0.01)
        chat.srv.touched(win32.ticks() - 1000)
    assert await alert == 1 and len(chat.sent) == 1
    assert dict(conn.execute("SELECT id, alerts FROM approvals").fetchall()) == {here: 0, away: 1}


async def test_a_reminder_on_its_way_is_said_when_the_owner_sits_down(chat, laptop_says):
    chat.srv.hold("Stretch.")
    async with chat.a.sending:
        due = asyncio.create_task(chat.srv.deliver_due())
        await asyncio.sleep(0.01)
        chat.srv.touched(win32.ticks() - 1000)
    assert await due == 1
    await chat.srv.text_kept()
    assert laptop_says == ["Stretch."] and chat.sent == []


# --- files for the owner's agents -------------------------------------------------------------------------


def paper(name="lease.txt", caption=None, uid=1, **over):
    u = msg(uid=uid, **over)
    del u["message"]["text"]
    u["message"]["document"] = {"file_id": name, "file_name": name}
    if caption:
        u["message"]["caption"] = caption
    return u


@pytest.fixture
def papers(tx, conn, trusted_phone, monkeypatch):
    """A phone that sends files. An agent's job goes in tx.jobs as (agent, request, names of files)."""
    tx.jobs, tx.docs, tx.piece = [], [], ""
    monkeypatch.setattr(texting, "ALBUM_WAIT", 0.05)

    async def download(file_id, most):
        return b"what " + file_id.encode()

    async def work(agent, request, past, follows, sent):
        tx.jobs.append((agent.name, request, sorted(p.name for p in sent.iterdir()) if sent else None))
        return "Done.", tx.piece, "Done."

    async def send_piece(_s, piece):
        tx.docs.append(piece)
        return next(numbers)

    monkeypatch.setattr(tx, "_download", download)
    monkeypatch.setattr(tx.a, "_work_as", work)
    monkeypatch.setattr(notify, "send_piece", send_piece)
    return tx


async def test_a_file_goes_to_the_agent_named_with_it(papers):
    await feed(
        papers, paper(caption="content studio, a post about Laree"), paper("b.pdf", "read this contract")
    )
    assert papers.jobs == [
        ("content-studio", "content studio, a post about Laree", ["lease.txt"]),
        ("contract-reader", "read this contract", ["b.pdf"]),
    ]
    assert papers.sent == ["Done.", "Done."]


async def test_two_files_for_one_agent_are_two_jobs(papers):
    await feed(papers, *(paper(n, "contract reader") for n in ("a.txt", "b.txt")))
    assert [j[2] for j in papers.jobs] == [["a.txt"], ["b.txt"]]


async def test_a_file_waits_for_the_name_of_an_agent(papers, brains):
    await feed(
        papers, paper(caption="what is wrong here?"), msg("how are you"), msg("my contract reader please")
    )
    assert papers.sent[0] == texting.FILE_FOR and len(papers.sent) == 3
    assert papers.jobs == [
        ("contract-reader", "what is wrong here?\nmy contract reader please", ["lease.txt"])
    ]
    await feed(papers, paper())
    papers.waiting = (*papers.waiting[:2], float("-inf"))
    await feed(papers, msg("contract reader"))
    assert papers.jobs[1][2] is None  # it waited too long


async def test_files_sent_together_are_one_job(papers):
    photo = msg(media_group_id="7")
    del photo["message"]["text"]
    photo["message"]["photo"] = [{"file_id": "small"}, {"file_id": "large"}]
    await feed(papers, paper(caption="contract reader", media_group_id="7"), photo)
    assert len(papers.jobs) == 1 and papers.jobs[0][2][0] == "lease.txt" and len(papers.jobs[0][2]) == 2


async def test_what_he_cannot_take_is_said(papers):
    await feed(papers, paper("a.exe", "contract reader"))
    big = paper("a.pdf", "contract reader")
    big["message"]["document"]["file_size"] = texting.MAX_FILE + 1
    await feed(papers, big)
    assert papers.sent == [texting.FILE_KIND, texting.FILE_TOO_BIG] and not papers.jobs


async def test_a_stop_ends_a_download(papers, monkeypatch, conn):
    begun = asyncio.Event()

    async def slow(*_):
        begun.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(papers, "_download", slow)
    await papers.handle([paper(caption="contract reader")])
    await begun.wait()
    await feed(papers, msg("stop everything"))
    assert is_halted(conn) and not papers.jobs
    await feed(papers, paper(caption="contract reader"))
    assert papers.sent[-1] == HALTED and not papers.jobs


async def test_a_key_said_with_a_file_goes_nowhere(papers):
    await feed(papers, paper(caption="contract reader, use sk-abcdefghijklmnopqrstuv"))
    assert not papers.jobs and papers.sent == [texting.KEY_SAID]
    assert not list(papers.a.desk.root.glob("*/sent/*"))  # the next request would send it


async def test_a_long_piece_comes_as_a_word_file_and_a_short_one_as_text(papers, monkeypatch):
    papers.piece = "# Lease\nShort."
    await feed(papers, msg("ask my contract reader"))
    assert papers.sent == ["Done.\n\n# Lease\nShort."] and not papers.docs
    papers.piece = "# Lease\n" + "word " * 1000
    await feed(papers, msg("ask my contract reader"))
    assert papers.sent[1:] == ["Done."] and papers.docs == [papers.piece]

    async def fails(*_):
        raise notify.Refused("HTTP 400")

    monkeypatch.setattr(notify, "send_piece", fails)
    await feed(papers, msg("ask my contract reader"))
    assert "".join(papers.sent[2:]).startswith("Done.\n\n# Lease")  # as text then


async def test_no_key_goes_out_in_a_word_file(tx, monkeypatch):
    seen = []

    def telegram(req):
        seen.append(req)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client(transport=httpx.MockTransport(telegram)))
    made = []
    monkeypatch.setattr(notify.word, "docx", lambda piece: made.append(piece) or b"FILE")
    assert await notify.send_piece(tx.s, "# My plan\nsk-abcdefghijklmnopqrstuv") == 7
    assert made == ["# My plan\n[key hidden]"]
    assert seen[0].url.path.endswith("/sendDocument") and b"My plan.docx" in seen[0].content
    await notify.send_piece(tx.s, "# Use sk-\x01abcdefgh**ijklmnopqrstuv**")
    assert b'filename="Use key hidden.docx"' in seen[1].content


async def test_a_real_download_may_be_bigger_than_a_voice_note(tx, ears, trusted_phone):
    ears.audio = b"x" * (noteproc.MAX_BYTES + 1)
    assert len(await tx._download("id", texting.MAX_FILE)) == len(ears.audio)


async def test_a_file_that_comes_late_is_not_taken_for_a_new_job(papers):
    await feed(papers, paper("a.txt", "contract reader", media_group_id="7"))
    await feed(papers, paper("b.txt", media_group_id="7"))
    assert papers.jobs[0][2] == ["a.txt"] and papers.sent[-1] == texting.FILE_LATE and not papers.waiting


async def test_any_caption_of_an_album_can_name_the_agent_but_not_two_of_them(papers):
    async def album(number, *captions):
        sent = [paper(f"{i}.txt", c, media_group_id=number) for i, c in enumerate(captions)]
        await feed(papers, *sent)

    await album("1", "Here is the schedule", "contract reader")
    await album("2", "Read this contract", "Here is the schedule")
    assert [(j[0], j[2]) for j in papers.jobs] == [("contract-reader", ["0.txt", "1.txt"])] * 2
    await album("3", "contract reader", "finance chief")
    assert len(papers.jobs) == 2 and papers.sent[-1] == texting.FILE_FOR


async def test_a_stop_before_its_turn_leaves_no_album_behind(papers):
    async with papers.lock:
        await papers.handle([paper(caption="contract reader", media_group_id="7")])
        await asyncio.sleep(0)
        await papers.handle([msg("stop everything")])
        await asyncio.gather(*papers.turns, return_exceptions=True)
    await asyncio.sleep(0)
    assert not papers.albums


async def test_a_waiting_file_is_kept_or_its_end_is_said(papers):
    await feed(papers, paper("a.txt"), paper("b.txt", "contract reader"))
    assert papers.waiting[0][0][0] == "a.txt"
    await feed(papers, paper("c.txt"))
    assert papers.sent[-1] == f"{texting.FILE_FOR} {texting.FILE_REPLACED}"


async def test_a_phone_that_was_limited_meanwhile_gets_no_file(papers, conn, monkeypatch):
    papers.piece = "# Lease\n" + "word " * 1000
    kept = []
    papers.hold = kept.append

    async def work(*_):
        set_state(conn, "phone.limited", "1")
        return "Done.", papers.piece, "Done."

    monkeypatch.setattr(papers.a, "_work_as", work)
    trusted = papers.a.phone_trusted
    asked = iter([True] * 50)
    real = papers.a.text_piece

    async def text_piece(piece):
        monkeypatch.setattr(papers.a, "phone_trusted", trusted)
        return await real(piece)

    monkeypatch.setattr(
        papers.a, "phone_trusted", lambda: next(asked)
    )  # it is limited just before the upload
    monkeypatch.setattr(papers.a, "text_piece", text_piece)
    await feed(papers, msg("ask my contract reader"))
    assert not papers.docs and not papers.sent
    assert len(kept) == 1 and isinstance(kept[0], notify.PhoneOnly)


@pytest.mark.parametrize("asked", [True, False])
async def test_a_file_to_keep_local_is_neither_sent_nor_kept(papers, asked):
    if asked:
        await feed(papers, paper(caption="contract reader, keep it local"))
    else:
        await feed(papers, paper(caption="keep it local"), msg("contract reader"))
    assert papers.sent[-1] == texting.NO_LOCAL and not papers.jobs
    assert not list(papers.a.desk.root.glob("*/sent/*"))


async def test_a_word_file_that_cannot_be_made_goes_as_text(tx, monkeypatch, trusted_phone):
    def fails(_piece):
        raise OSError

    monkeypatch.setattr(notify.word, "docx", fails)
    assert await tx.a.text_piece("# A") is False


async def test_a_file_that_was_coming_when_the_phone_was_limited_is_not_kept(papers, conn, monkeypatch):
    async def download(*_):
        set_state(conn, "phone.limited", "1")
        return b"x"

    monkeypatch.setattr(papers, "_download", download)
    await feed(papers, paper(caption="contract reader"))
    assert papers.sent == [texting.NO_FILES] and not papers.jobs
    assert not list(papers.a.desk.root.glob("*/sent/*"))


async def test_a_piece_is_kept_when_the_phone_is_limited_during_the_work(papers, conn, monkeypatch):
    kept = []
    papers.hold = kept.append

    async def work(*_):
        set_state(conn, "phone.limited", "1")
        return "Done.", "# Lease", "Done."

    monkeypatch.setattr(papers.a, "_work_as", work)
    await feed(papers, msg("ask my contract reader"))
    assert kept == ["Answer to your text: Done.", "# Lease"] and isinstance(kept[1], notify.PhoneOnly)
    assert papers.sent == [texting.WAITING]


async def test_files_that_wait_too_long_are_let_go_without_another_text(papers, monkeypatch):
    monkeypatch.setattr(texting, "FILE_WAIT", 0.05)
    await feed(papers, paper())
    assert papers.waiting
    await papers._forget(papers.waiting[2] - 1)  # of an earlier file
    assert papers.waiting
    await until(lambda: papers.waiting is None)


async def test_files_that_wait_too_long_are_let_go_also_after_a_halt(papers, monkeypatch):
    monkeypatch.setattr(texting, "FILE_WAIT", 0.05)
    await feed(papers, paper())
    async with papers.lock:  # another job
        await until(lambda: papers.turns)  # its time is over
        papers.a.halt()  # at the laptop
        await asyncio.sleep(0)
        assert papers.waiting
    await until(lambda: papers.waiting is None)


async def test_a_yes_is_not_sure_after_a_halt_while_a_file_was_on_its_way(chat, monkeypatch):
    await ask_about(chat, "Sam")
    await feed(chat, msg("what's waiting"))
    there = asyncio.Event()

    async def never(*_):
        there.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(notify, "send_piece", never)
    piece = asyncio.create_task(chat.a.text_piece("# Plan"))
    await there.wait()
    piece.cancel()  # as a halt does
    with pytest.raises(asyncio.CancelledError):
        await piece
    assert chat.a.question_for(float("inf")) == (("approval", 1), False)


@pytest.mark.parametrize("arrives", [True, False])
async def test_a_yes_waits_for_a_file_that_is_on_its_way_and_is_not_sure_then(chat, monkeypatch, arrives):
    await ask_about(chat, "Sam")
    await feed(chat, msg("what's waiting"))
    there, answered = asyncio.Event(), asyncio.Event()

    async def slow(*_):
        number = next(numbers)
        there.set()
        await answered.wait()
        if not arrives:
            raise notify.Unsent("ReadTimeout")
        return number

    monkeypatch.setattr(notify, "send_piece", slow)
    piece = asyncio.create_task(chat.a.text_piece("# Plan"))
    await there.wait()
    turn = asyncio.create_task(feed(chat, msg("yes", 2)))
    await asyncio.sleep(0.05)
    assert not turn.done()
    answered.set()
    await asyncio.gather(piece, turn)
    assert piece.result() is arrives and chat.done == [] and texting.UNSURE in chat.sent[-1]


async def test_an_agent_named_in_time_gets_the_files_also_when_its_turn_comes_late(papers, monkeypatch):
    monkeypatch.setattr(texting, "FILE_WAIT", 0.2)
    await feed(papers, paper())
    async with papers.lock:  # another job
        await papers.handle([msg("contract reader")])
        await asyncio.sleep(0.4)
    await asyncio.gather(*papers.turns)
    assert papers.jobs == [("contract-reader", "contract reader", ["lease.txt"])]


async def test_files_that_waited_are_not_saved_once_he_is_halted(papers):
    await feed(papers, paper())
    papers.a.halt()  # at the laptop
    await feed(papers, msg("contract reader"))
    assert papers.sent[-1] == HALTED and not papers.jobs
    assert not list(papers.a.desk.root.glob("*/sent/*"))
