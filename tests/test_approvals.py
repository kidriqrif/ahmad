"""Approvals, learning offers, rule commands and undo: the Level 3 path and how the owner answers it."""

import asyncio
import re
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
import yaml

from ahmad.assistant import NOT_VERIFIED, YES_UNVERIFIED, Assistant
from ahmad.core import store
from ahmad.core.store import open_store, set_state
from ahmad.intents import REPLIES, match_command, match_reply, match_rule
from ahmad.policy import ALIASES, LEARN_AFTER, WHY, Action, Gate, _dump, _load, kind_for, load_rules


@pytest.fixture
def gate(settings, conn):
    g = Gate(conn, settings.ahmad_home / "autonomy.yaml")
    g.ran = []

    def handler(kind):
        async def h(a):
            g.ran.append(a.target)
            return f"did {kind}"

        return h

    for k in ("message.contact", "money.pay", "read.web"):
        g.register(k, handler(k))
    return g


def decisions(conn, kind):
    return [r[0] for r in conn.execute("SELECT decision FROM audit WHERE kind=? ORDER BY id", (kind,))]


@pytest.fixture
def ahmad(settings, conn, brains):
    a = Assistant(settings, conn, brains)
    a.ran = []

    async def message(act):
        a.ran.append(act.target)
        return f"Sent to {act.target}."

    a.gate.register("message.contact", message)
    return a


async def say(a, text, verified=False):
    return " ".join([line async for line in a.hear(text, verified)])


def queue(target="Sam"):
    """A Level 3 action waiting for the owner, as a later skill would queue it."""
    return Action("message.contact", target=target, summary=f"message {target}")


# --- phrasings ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("said", "phrase"), [(s, p) for s, ps in REPLIES.items() for p in ps])
def test_every_reply_phrasing(said, phrase):
    assert match_reply(f"Ahmad, {phrase}.") == said


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("always ask me about reminders", ("ask", "reminders")),
        ("Ahmad, always ask me before web searches", ("ask", "web searches")),
        ("always check with me about the weather", ("ask", "the weather")),
        ("always check with me before payments", ("ask", "payments")),
        ("you can just do reminders", ("just", "reminders")),
        ("just handle newsletters", ("just", "newsletters")),
        ("just do timers on your own", ("just", "timers")),
        ("stop asking me about searches", ("allow", "searches")),
        ("stop asking me before the weather", ("allow", "the weather")),
        ("you can handle drafts yourself", ("allow", "drafts")),
        ("you can do invites on your own", ("allow", "invites")),
    ],
)
def test_every_rule_phrasing(text, want):
    assert match_rule(text) == want


@pytest.mark.parametrize("text", ["just do it", "you can just do that", "ask me about my day", "do it"])
def test_not_rules(text):
    assert match_rule(text) is None


def test_every_alias_maps_back_to_its_kind():
    for kind, names in ALIASES.items():
        for n in names:
            assert kind_for(n) == kind
    assert kind_for("the booking") is None


def test_action_survives_the_queue():
    due = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    a = Action("self.reminder", details={"due": due, "text": "x"}, summary="remind you")
    assert _load(_dump(a)) == a


# --- the gate -----------------------------------------------------------------------------------------


async def test_level_3_is_queued_with_why_and_how_to_answer(gate, conn):
    out = await gate.run(Action("message.contact", target="Sam", summary="message Sam"))
    assert out.status == "needs_approval" and gate.ran == []
    assert "message Sam" in out.text and "Press the key and say yes" in out.text
    assert "nothing happens" in out.text
    assert gate.waiting() == [out.approval]


async def test_approve_runs_exactly_once(gate, conn):
    n = (await gate.run(Action("message.contact", target="Sam"))).approval
    assert (await gate.approve(n)).status == "ran"
    assert (await gate.approve(n)).status == "gone"
    assert gate.ran == ["Sam"] and gate.waiting() == []
    assert decisions(conn, "message.contact") == ["needs_approval", "approved"]


async def test_rejected_and_expired_never_run(gate, conn):
    a = (await gate.run(Action("message.contact", target="A"))).approval
    b = (await gate.run(Action("message.contact", target="B"))).approval
    gate.reject(a)
    conn.execute("UPDATE approvals SET expires='2000-01-01T00:00:00+00:00' WHERE id=?", (b,))
    assert gate.waiting() == []
    assert (await gate.approve(a)).status == "gone" and (await gate.approve(b)).status == "gone"
    assert gate.ran == []
    assert decisions(conn, "message.contact") == ["needs_approval", "needs_approval", "rejected", "expired"]


async def test_approve_refused_while_halted(gate, conn):
    n = (await gate.run(Action("message.contact", target="Sam"))).approval
    set_state(conn, "halt", "1")
    assert (await gate.approve(n)).status == "halted"
    assert gate.ran == [] and gate.waiting() == [n]  # still there for after the owner says carry on


async def test_learning_offer_after_three_default_approvals(gate):
    for _ in range(LEARN_AFTER):
        assert not gate.offer_due("message.contact")
        await gate.approve((await gate.run(Action("message.contact"))).approval)
    assert gate.offer_due("message.contact")
    gate.offered("message.contact")
    assert not gate.offer_due("message.contact")  # counting starts again


async def test_a_kind_only_a_model_raised_is_never_offered(gate):
    for _ in range(LEARN_AFTER):
        await gate.approve((await gate.run(Action("read.web"), suggested=3)).approval)
    assert not gate.offer_due("read.web")


async def test_floored_kinds_are_never_offered(gate):
    for _ in range(LEARN_AFTER + 1):
        await gate.approve((await gate.run(Action("money.pay"))).approval)
    assert not gate.offer_due("money.pay")


def reasons(conn):
    return [r[0] for r in conn.execute("SELECT reason FROM approvals ORDER BY id")]


async def test_approvals_asked_for_by_a_rule_dont_count(gate, settings, conn):
    settings.ahmad_home.mkdir(exist_ok=True)
    (settings.ahmad_home / "autonomy.yaml").write_text(
        "rules:\n- {said: x, kind: message.contact, level: 3}\n"
    )
    for _ in range(LEARN_AFTER):
        await gate.approve((await gate.run(Action("message.contact"))).approval)
    assert reasons(conn) == ["rule"] * LEARN_AFTER
    assert not gate.offer_due("message.contact")


async def test_approvals_asked_for_by_a_pause_dont_count(gate, conn):
    set_state(conn, "autonomy_paused", "1")
    for _ in range(LEARN_AFTER):
        await gate.approve((await gate.run(Action("message.contact"))).approval)
    assert reasons(conn) == ["paused"] * LEARN_AFTER
    assert not gate.offer_due("message.contact")


async def test_a_halt_mid_run_closes_the_approval(gate, conn):
    started = asyncio.Event()

    async def hangs(a):
        started.set()
        await asyncio.Event().wait()

    gate.handlers["message.contact"] = hangs
    for _ in range(LEARN_AFTER):
        task = asyncio.create_task(gate.approve((await gate.run(Action("message.contact"))).approval))
        await asyncio.wait_for(started.wait(), 1)
        started.clear()
        task.cancel()  # what a halt does to the running request
        with pytest.raises(asyncio.CancelledError):
            await task
    assert [r[0] for r in conn.execute("SELECT decision FROM approvals")] == ["cancelled"] * LEARN_AFTER
    assert decisions(conn, "message.contact")[-1] == "cancelled"
    assert not gate.offer_due("message.contact")


# --- the owner answering ------------------------------------------------------------------------------


async def test_inline_ask_then_yes_needs_the_key(ahmad, settings, conn):
    set_state(conn, "autonomy_paused", "1")  # makes the reminder Level 3
    asked = await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    assert "remind you to stretch in 5 minutes" in asked and "autonomy's paused" in asked
    assert await say(ahmad, "yes") == YES_UNVERIFIED  # the follow-up window: not sure it's the owner
    assert conn.execute("SELECT count(*) FROM reminders").fetchone()[0] == 0
    assert await say(ahmad, "Ahmad, yes", verified=True) == "Okay, I'll remind you to stretch in 5 minutes."
    assert conn.execute("SELECT count(*) FROM reminders").fetchone()[0] == 1


async def test_a_reminder_approved_later_says_the_clock_time(ahmad, conn):
    set_state(conn, "autonomy_paused", "1")
    await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    [(n, raw)] = conn.execute("SELECT id, action FROM approvals").fetchall()
    late = _load(raw)
    late.details["made"] -= timedelta(minutes=3)  # asked 3 minutes ago: "in 5 minutes" would be wrong now
    conn.execute("UPDATE approvals SET action=? WHERE id=?", (_dump(late), n))
    assert (await say(ahmad, "yes", verified=True)).startswith("Okay, it's set for ")
    assert conn.execute("SELECT count(*) FROM reminders").fetchone()[0] == 1


async def test_a_dated_reminder_approved_later_says_the_day(ahmad, conn):
    set_state(conn, "autonomy_paused", "1")
    await say(ahmad, "remind me in 3 days to stretch", verified=True)
    [(n, raw)] = conn.execute("SELECT id, action FROM approvals").fetchall()
    late = _load(raw)
    late.details["made"] -= timedelta(minutes=3)
    conn.execute("UPDATE approvals SET action=? WHERE id=?", (_dump(late), n))
    assert f" on {late.details['due'].astimezone():%A}, " in await say(ahmad, "yes", verified=True)


async def test_a_reminder_approved_after_its_time_isnt_set(ahmad, conn):
    set_state(conn, "autonomy_paused", "1")
    await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    [(n, raw)] = conn.execute("SELECT id, action FROM approvals").fetchall()
    late = _load(raw)
    late.details["due"] -= timedelta(hours=1)  # the owner answered after the time asked for
    conn.execute("UPDATE approvals SET action=? WHERE id=?", (_dump(late), n))
    assert "which has passed, so I haven't set it" in await say(ahmad, "yes", verified=True)
    assert conn.execute("SELECT count(*) FROM reminders").fetchone()[0] == 0
    assert decisions(conn, "self.reminder")[-1] == "failed"
    assert conn.execute("SELECT decision FROM approvals WHERE id=?", (n,)).fetchone()[0] == "failed"


async def test_yes_while_halted_doesnt_ask_again(ahmad, conn):
    n = (await ahmad.gate.run(queue())).approval
    ahmad.open = ("approval", n)
    set_state(conn, "halt", "1")
    assert (
        await say(ahmad, "yes", verified=True) == "I'm stopped right now. Say carry on when you want me back."
    )
    assert ahmad.ran == [] and ahmad.gate.waiting() == [n]


async def test_no_works_from_any_turn(ahmad, conn):
    n = (await ahmad.gate.run(queue())).approval
    ahmad.open = ("approval", n)
    assert await say(ahmad, "no thanks") == "Okay, I won't."
    assert ahmad.ran == [] and ahmad.gate.waiting() == []


async def test_an_ask_stays_out_of_what_the_brains_see(ahmad, conn, brains):
    set_state(conn, "autonomy_paused", "1")
    await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    await say(ahmad, "thank you")  # noise in the follow-up window closes the question
    await say(ahmad, "yes", verified=True)
    assert "stretch" not in str(brains["nim"].seen)


async def test_yes_with_nothing_asked_goes_to_the_brains(ahmad, brains):
    await ahmad.gate.run(queue())  # waiting, but Ahmad isn't asking about it right now
    assert await say(ahmad, "yes", verified=True) == "from nim"
    assert ahmad.ran == []


async def test_another_turn_closes_the_question(ahmad, brains):
    await say(ahmad, "whats waiting", verified=True)  # nothing
    n = (await ahmad.gate.run(queue())).approval
    ahmad.open = ("approval", n)
    await say(ahmad, "what's the time", verified=True)
    assert await say(ahmad, "yes", verified=True) == "from nim"
    assert ahmad.ran == []


async def test_whats_waiting_goes_one_at_a_time(ahmad):
    assert await say(ahmad, "what's waiting for me") == "Nothing's waiting for you."
    for who in ("Sam", "Mia"):
        await ahmad.gate.run(queue(who))
    first = await say(ahmad, "is anything waiting for me?")
    assert first.startswith("2 things are waiting. First one.") and "message Sam" in first
    second = await say(ahmad, "no")
    assert second.startswith("Okay, I won't. Next one.") and "message Mia" in second
    assert await say(ahmad, "go ahead", verified=True) == "Sent to Mia."
    assert ahmad.ran == ["Mia"]


async def test_learning_offer_needs_a_verified_yes(ahmad, settings):
    for i in range(LEARN_AFTER):
        await ahmad.gate.run(queue(f"p{i}"))
        await say(ahmad, "whats waiting", verified=True)
        reply = await say(ahmad, "yes", verified=True)
    assert "Want me to stop asking?" in reply
    assert await say(ahmad, "yes") == YES_UNVERIFIED
    assert load_rules(settings.ahmad_home / "autonomy.yaml") == {}
    assert await say(ahmad, "yes", verified=True) == "Okay, I'll handle messages myself and tell you after."
    assert load_rules(settings.ahmad_home / "autonomy.yaml") == {"message.contact": 2}


async def test_learning_offer_no_keeps_asking(ahmad, settings):
    for i in range(LEARN_AFTER):
        await ahmad.gate.run(queue(f"p{i}"))
        await say(ahmad, "whats waiting", verified=True)
        await say(ahmad, "yes", verified=True)
    assert await say(ahmad, "no") == "Okay, I'll keep asking."
    assert load_rules(settings.ahmad_home / "autonomy.yaml") == {}
    assert not ahmad.gate.offer_due("message.contact")


# --- rule commands ------------------------------------------------------------------------------------


async def test_always_ask_works_from_any_turn(ahmad, settings, conn):
    assert (
        await say(ahmad, "always ask me about reminders")
        == "Okay, I'll always ask you first about reminders."
    )
    assert load_rules(settings.ahmad_home / "autonomy.yaml") == {"self.reminder": 3}
    asked = await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    assert "your rules say to ask" in asked
    assert conn.execute("SELECT count(*) FROM reminders").fetchone()[0] == 0


async def test_just_do_needs_a_verified_speaker(ahmad, settings):
    await say(ahmad, "always ask me about searches")
    assert await say(ahmad, "you can just do searches") == NOT_VERIFIED
    assert load_rules(settings.ahmad_home / "autonomy.yaml") == {"read.web": 3}
    assert (
        await say(ahmad, "you can just do searches", verified=True)
        == "Okay, I'll just do searches without asking."
    )
    assert load_rules(settings.ahmad_home / "autonomy.yaml") == {"read.web": 1}


async def test_floored_kinds_are_refused_with_the_reason(ahmad, settings):
    reply = await say(ahmad, "you can just do payments", verified=True)
    assert reply == "Money always needs your okay. That's built in, so I can't change it."
    assert not (settings.ahmad_home / "autonomy.yaml").exists()


async def test_unknown_x_changes_nothing(ahmad, settings):
    reply = await say(ahmad, "always ask me about the booking", verified=True)
    assert reply == "I don't know what the booking covers yet, so I haven't changed anything."
    assert not (settings.ahmad_home / "autonomy.yaml").exists()


async def test_just_do_with_an_unknown_x_is_an_ordinary_request(ahmad, settings, brains):
    assert await say(ahmad, "just do the maths for me", verified=True) == "from nim"
    assert not (settings.ahmad_home / "autonomy.yaml").exists()


async def test_a_rule_that_cant_be_written_says_so(ahmad, monkeypatch):
    def full(*a):
        raise OSError("disk full")

    monkeypatch.setattr("ahmad.assistant.save_rule", full)
    assert (
        await say(ahmad, "always ask me about reminders")
        == "I couldn't save that rule, so nothing's changed."
    )


async def test_a_broken_rules_file_is_never_overwritten(ahmad, settings):
    settings.ahmad_home.mkdir(exist_ok=True)
    path = settings.ahmad_home / "autonomy.yaml"
    path.write_text("rules: [oops")
    assert "can't save that" in await say(ahmad, "always ask me about reminders")
    assert path.read_text() == "rules: [oops"


async def test_read_rules(ahmad, settings):
    assert (await say(ahmad, "what are my rules")).startswith("You haven't set any rules")
    await say(ahmad, "always ask me about the weather")
    await say(ahmad, "you can just do messages", verified=True)
    reply = await say(ahmad, "what are my rules")
    assert reply.startswith(
        "You've told me to always ask about the weather and handle messages and tell you after."
    )
    data = yaml.safe_load((settings.ahmad_home / "autonomy.yaml").read_text())
    assert data["rules"][0]["said"] == "always ask me about the weather"


# --- undo ---------------------------------------------------------------------------------------------


async def test_undo_cancels_the_reminder_just_set(ahmad, conn):
    await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    assert await say(ahmad, "undo that") == "Okay, I've cancelled that reminder."
    assert ahmad.skills.pending() == []
    assert await say(ahmad, "undo that") == "There's nothing I can undo."


async def test_undo_after_it_went_off(ahmad, conn):
    await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    conn.execute("UPDATE reminders SET delivered='2026-12-01T00:00:00+00:00'")
    assert await say(ahmad, "cancel that") == "That one's already gone off, so I can't undo it."


async def test_undo_expires(ahmad, conn):
    await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    conn.execute("UPDATE undo SET expires='2000-01-01T00:00:00+00:00'")
    assert await say(ahmad, "undo") == "There's nothing I can undo."
    assert len(ahmad.skills.pending()) == 1


async def test_undo_while_paused_asks_and_a_yes_does_it(ahmad, conn):
    await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    set_state(conn, "autonomy_paused", "1")
    asked = await say(ahmad, "undo that", verified=True)
    assert "cancel that reminder" in asked and len(ahmad.skills.pending()) == 1
    assert await say(ahmad, "yes", verified=True) == "Okay, I've cancelled that reminder."
    assert ahmad.skills.pending() == []
    assert await say(ahmad, "undo that", verified=True) == "There's nothing I can undo."


async def test_cancel_that_answers_an_open_question_first(ahmad):
    await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    n = (await ahmad.gate.run(queue())).approval
    ahmad.open = ("approval", n)
    assert await say(ahmad, "cancel that") == "Okay, I won't."
    assert len(ahmad.skills.pending()) == 1  # the reminder was not undone


def test_undo_and_waiting_dont_loosen():
    for phrase in ("undo that", "whats waiting", "what are my rules"):
        assert not match_command(phrase).loosens


# --- the store ----------------------------------------------------------------------------------------


def test_v1_database_migrates_with_its_rows(tmp_path):
    path = tmp_path / "v1.db"
    c = sqlite3.connect(path)
    for stmt in store._split(store.MIGRATIONS[0]):
        c.execute(stmt)
    c.execute("PRAGMA user_version=1")
    c.execute(
        "INSERT INTO reminders(due, text, created) VALUES ('2026-12-01T00:00:00+00:00', 'Reminder: x.', 'n')"
    )
    c.execute("INSERT INTO audit(ts, actor, kind, decision, detail) VALUES ('t', 'core', 'k', 'ran', '{}')")
    c.commit()
    c.close()
    c = open_store(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == store.VERSION == 11
    assert c.execute("SELECT text FROM reminders").fetchone()[0] == "Reminder: x."
    assert c.execute("SELECT count(*) FROM audit").fetchone()[0] == 1
    assert c.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM undo").fetchone()[0] == 0
    c.close()


# --- recap --------------------------------------------------------------------------------------------


async def test_recap_counts_today_from_the_audit_log(ahmad, brains):
    assert await say(ahmad, "what did you do today") == "Nothing much today so far."
    await say(ahmad, "what's the capital of France", verified=True)
    await say(ahmad, "remind me in 5 minutes to stretch", verified=True)
    await say(ahmad, "you can do things on your own again")  # unverified: turned down
    await ahmad.gate.run(queue())
    assert await say(ahmad, "give me a recap") == (
        "Today I've handled one question and one reminder set. "
        "I turned down one request because I wasn't sure it was you. One thing is waiting for your okay."
    )
    assert brains["nim"].calls == 1  # the recap itself never goes to a brain


# --- phone calls: verified=False, call=True ---------------------------------------------------------------

OLD_ASK = (
    "I need your okay to message Sam, because I don't do that kind of thing on my own. "
    "If you leave it, nothing happens. Press the key and say yes, or just say no."
)
CALL_ASK = (
    "I want to message Sam. I'm asking because I don't do that kind of thing on my own. "
    "If you leave it, nothing happens. What do you say?"
)


async def on_call(a, text, trace=None):
    return " ".join([line async for line in a.hear(text, False, trace, call=True)])


@pytest.mark.parametrize("said", ["yes", "okay", "sure"])
async def test_a_call_yes_runs_only_the_open_approval_and_only_once(ahmad, said):
    first = (await ahmad.gate.run(queue("Sam"))).approval
    second = (await ahmad.gate.run(queue("Mia"))).approval
    ahmad.open = ("approval", second)
    trace = {}
    out = await on_call(ahmad, said, trace)
    assert ahmad.ran == ["Mia"] and ahmad.gate.waiting() == [first]
    assert out == f"Sent to Mia. Next one. {CALL_ASK}"
    assert trace["asked"] == first and ahmad.open == ("approval", first)
    ahmad.open = ("approval", second)  # even pointed back at it, it can't run again
    await on_call(ahmad, said)
    assert ahmad.ran == ["Mia"] and ahmad.gate.waiting() == [first]


@pytest.mark.parametrize("said", ["yes", "okay", "sure"])
async def test_a_call_yes_with_no_open_question_approves_nothing(ahmad, said):
    n = (await ahmad.gate.run(queue())).approval
    await on_call(ahmad, said)
    assert ahmad.ran == [] and ahmad.gate.waiting() == [n]


@pytest.mark.parametrize("stale", ["expired", "decided"])
async def test_a_call_yes_to_a_stale_approval_runs_nothing(ahmad, conn, stale):
    n = (await ahmad.gate.run(queue())).approval
    ahmad.open = ("approval", n)
    if stale == "expired":
        conn.execute("UPDATE approvals SET expires='2000-01-01T00:00:00+00:00' WHERE id=?", (n,))
    else:
        ahmad.gate.reject(n)
    assert "gone already" in await on_call(ahmad, "yes")
    assert ahmad.ran == []


async def test_a_call_yes_to_an_offer_is_refused_and_saves_no_rule(ahmad):
    ahmad.open = ("offer", "message.contact")
    assert await on_call(ahmad, "yes") == YES_UNVERIFIED
    assert ahmad.open == ("offer", "message.contact") and not ahmad.gate.rules_path.exists()


async def test_a_call_approval_never_offers_to_stop_asking(ahmad, conn):
    before = store.get_state(conn, "offered:message.contact")
    for _ in range(LEARN_AFTER):
        ahmad.open = ("approval", (await ahmad.gate.run(queue())).approval)
        out = await on_call(ahmad, "yes")
    assert out == "Sent to Sam." and ahmad.open is None
    assert store.get_state(conn, "offered:message.contact") == before
    assert ahmad.gate.offer_due("message.contact")  # still to be asked at the laptop


async def test_every_way_of_asking_on_a_call(ahmad, conn):
    set_state(conn, "autonomy_paused", "1")  # so that a skill and an undo both need an approval
    trace = {}
    skill = await on_call(ahmad, "remind me to stretch in ten minutes", trace)
    assert skill.startswith("I want to ") and "Press the key" not in skill
    assert trace["asked"] == ahmad.open[1] == ahmad.gate.waiting()[0]
    ahmad.gate.reject(trace["asked"])

    conn.execute(
        "INSERT INTO undo(inverse, created, expires) VALUES (?,?,?)",
        (_dump(queue()), store.now(), store.now(timedelta(hours=1))),
    )
    ahmad.open, trace = None, {}
    undo = await on_call(ahmad, "undo that", trace)
    assert undo.startswith("I want to message Sam.") and "Press the key" not in undo
    assert trace["asked"] == ahmad.open[1] == ahmad.gate.waiting()[0]

    ahmad.open, trace = None, {}
    waiting = await on_call(ahmad, "whats waiting", trace)
    assert (
        waiting.startswith("One thing's waiting. I want to message Sam.") and "Press the key" not in waiting
    )
    assert trace["asked"] == ahmad.open[1] == ahmad.gate.waiting()[0]

    second = (await ahmad.gate.run(queue("Mia"))).approval
    trace = {}
    after = await on_call(ahmad, "no", trace)
    assert (
        after.startswith("Okay, I won't. Next one. I want to message Mia.") and "Press the key" not in after
    )
    assert trace["asked"] == ahmad.open[1] == second


async def test_off_a_call_the_question_is_worded_as_before_and_nothing_is_traced(ahmad):
    n = (await ahmad.gate.run(queue())).approval
    assert ahmad.gate.ask(n) == OLD_ASK and ahmad.gate.ask(n, call=True) == CALL_ASK
    trace = {}
    out = [line async for line in ahmad.hear("whats waiting", True, trace)]
    assert out == [f"One thing's waiting. {OLD_ASK}"] and "asked" not in trace


@pytest.mark.parametrize("reason", list(WHY))
async def test_no_sentence_of_a_call_question_reads_as_a_reply(gate, conn, reason):
    n = (await gate.run(queue())).approval
    conn.execute("UPDATE approvals SET reason=? WHERE id=?", (reason, n))
    text = gate.ask(n, call=True)
    heads = "Next one. One thing's waiting. 2 things are waiting. First one."
    for part in (text, *re.split(r"(?<=[.?])\s+", f"{text} {heads}")):
        assert match_reply(part) is None, part


@pytest.mark.parametrize("kind", ["read.email", "draft"])
async def test_a_call_yes_never_opens_the_email(ahmad, conn, kind):
    store.set_state(conn, "autonomy_paused", "1")
    n = (await ahmad.gate.run(Action(kind, target="inbox", summary="look at your new email"))).approval
    assert n
    ahmad.open = ("approval", n)
    assert await on_call(ahmad, "yes") == YES_UNVERIFIED
    assert ahmad.gate.waiting() == [n]  # for the key, at the laptop
    assert await say(ahmad, "yes", verified=True) != YES_UNVERIFIED and ahmad.gate.waiting() == []


async def test_a_slow_yes_does_not_open_the_next_question_after_another_turn(ahmad):
    go, started = asyncio.Event(), asyncio.Event()

    async def slow(act):
        started.set()
        await go.wait()
        return "Done."

    ahmad.gate.register("text.anyone", slow)
    first = (await ahmad.gate.run(Action("text.anyone"))).approval
    second = (await ahmad.gate.run(queue("Mia"))).approval
    ahmad.open = ("approval", first)
    answer = asyncio.create_task(say(ahmad, "yes", verified=True))
    await started.wait()
    await say(ahmad, "how are you", verified=True)  # they spoke over him, so his next line is not heard
    go.set()
    assert await answer == "Done." and ahmad.open is None
    await say(ahmad, "yes", verified=True)
    assert ahmad.ran == [] and ahmad.gate.waiting() == [second]


async def test_the_recap_counts_reminders_and_not_what_else_was_said(ahmad, conn):
    add = "INSERT INTO reminders(due, text, created, delivered) VALUES (?,?,?,?)"
    t = store.now()
    conn.execute(add, (t, "Good morning.", t, t))  # a brief: held, so due the moment it was made
    store.audit(conn, "core", "message.owner", "delivered", 1, brief=True)
    store.audit(conn, "core", "message.owner", "delivered", 1, reminder=1)
    assert await say(ahmad, "what did you do today") == "Nothing much today so far."
    conn.execute(add, (t, "Reminder: eat.", store.now(-timedelta(minutes=5)), t))
    assert await say(ahmad, "what did you do today") == "Today I've handled one reminder said."
