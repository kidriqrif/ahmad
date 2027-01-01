"""The owner's agents running by themselves: when, how often, where the result goes, and who may set it."""

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from conftest import until
from test_agents import PIECE, ask, hire, put
from test_mail import PEOPLE, FakeImap
from test_server import ME, Frontend

from ahmad import agents, mail, schedules, skills
from ahmad.assistant import AGENT_SILENT, LAREE_UNVERIFIED, Assistant
from ahmad.core import notify
from ahmad.core.store import get_state, set_state
from ahmad.intents import normalise
from ahmad.server import ASK_AGAIN, UNTEXTED, Server

NOW = datetime.now().astimezone()
TODAY = NOW.date().isoformat()
COACH = "customer-listener"  # needs a file and no mail


@pytest.fixture
def a(settings, conn, brains):
    return Assistant(settings, conn, brains)


@pytest.fixture
def srv(settings, conn, a):
    conn.execute("DELETE FROM schedules")
    s = Server(settings, conn, a, owner_sid=ME)
    s.clients.add(Frontend(lambda: None))
    return s


@pytest.fixture
def phone(monkeypatch, trusted_phone):
    """Telegram works. Gives the Word files that went there."""
    files = []

    async def send_piece(_s, piece):
        files.append(piece)
        return 5

    monkeypatch.setattr(notify, "configured", lambda s: True)
    monkeypatch.setattr(notify, "send_piece", send_piece)
    return files


def at(hour, minute=0, days=0):
    return (NOW + timedelta(days=days)).replace(hour=hour, minute=minute, second=0, microsecond=0)


def plan(conn, name=COACH, when="08:00", days="0123456", request="", last=""):
    conn.execute("INSERT INTO schedules VALUES (?,?,?,?,?,NULL,0)", (name, days, when, request, last))


def held(conn):
    return [r["text"] for r in conn.execute("SELECT text FROM reminders ORDER BY id")]


def texted(conn):
    return [text for _, text, _ in json.loads(get_state(conn, UNTEXTED) or "[]")]


def test_two_are_on_from_the_start_but_not_on_the_day_of_the_install(conn):
    rows = {r["agent"]: r for r in schedules.rows(conn)}
    assert {n: (r["days"], r["at"]) for n, r in rows.items()} == {
        "chief-of-staff": ("01234", "08:00"),
        "promise-keeper": ("01234", "17:00"),
    }
    assert not any(schedules.due(r, at(23)) for r in rows.values())
    monday = at(8, days=7 - NOW.weekday())
    assert schedules.due(rows["chief-of-staff"], monday)
    assert not schedules.due(rows["chief-of-staff"], monday - timedelta(minutes=1))
    assert not schedules.due(rows["chief-of-staff"], monday - timedelta(days=1))  # a Sunday


async def test_a_missed_run_comes_once_the_same_day(srv, a, conn):
    plan(conn)
    put(a, COACH, "reviews.txt", "It is slow.")
    brain = hire(a, PIECE, "PASS")
    await srv.run_agents(at(7, 59))
    assert brain.calls == 0
    await srv.run_agents(at(15))
    await srv.run_agents(at(15, 1))
    assert brain.calls == 2 and agents.SCHEDULED in brain.seen[0][-1]["content"]
    (said,) = held(conn)
    assert said.startswith("Your customer listener: Two clauses are bad.") and "Rent is 900" not in said
    assert list((a.desk.folder(agents.BY_NAME[COACH]) / "written").iterdir())
    assert not a.history  # "make it shorter" is not about this


async def test_what_the_owner_set_it_up_with_is_told(srv, a, conn):
    plan(conn, "research-analyst", request="ask my research analyst every day at 8 for news on chips")
    brain = hire(a, "Nothing new.", web=agents.WEB)
    await srv.run_agents(at(9))
    assert "news on chips" in brain.seen[0][-1]["content"]


async def test_the_seventh_of_a_day_is_skipped_and_said(srv, a, conn):
    names = [x.name for x in agents.AGENTS if not (x.sees or x.file or x.web)][:3]
    names += [x.name for x in agents.AGENTS if x.file and not x.sees][:4]
    brain = hire(a, *["Done."] * 7)
    a.brains[f"agent {agents.SEARCH}"] = brain
    a.brains[f"agent {agents.WEB}"] = brain
    for name in names:
        plan(conn, name)
        put(a, name, "a.txt", "x")
    await ask(a, "ask my app builder to help")  # asked for: does not count
    await srv.run_agents(at(NOW.hour, NOW.minute).replace(hour=23))
    assert brain.calls == 7
    (skipped,) = [x for x in held(conn) if "I skipped your" in x]
    assert "6 times" in skipped
    assert not any(schedules.due(r, at(23)) for r in schedules.rows(conn))


async def test_away_gets_it_all_by_telegram(srv, a, conn, phone):
    plan(conn)
    put(a, COACH, "reviews.txt", "It is slow.")
    hire(a, PIECE, "PASS")
    await srv.run_agents(at(9))
    (text,) = texted(conn)
    assert "Two clauses are bad." in text and "Rent is 900." in text
    assert not held(conn) and not phone


async def test_away_gets_a_long_piece_as_a_file(srv, a, conn, phone):
    plan(conn)
    put(a, COACH, "reviews.txt", "It is slow.")
    hire(a, PIECE + "x" * notify.MAX_TEXT, "PASS")
    await srv.run_agents(at(9))
    (text,), (file,) = texted(conn), phone
    assert "Two clauses are bad." in text and "Rent is 900." not in text and "Rent is 900." in file


async def test_at_the_laptop_nothing_goes_to_the_phone(srv, a, conn, phone):
    plan(conn)
    put(a, COACH, "reviews.txt", "It is slow.")
    hire(a, PIECE, "PASS")
    srv.used = datetime.now().astimezone()
    await srv.run_agents(at(9))
    assert held(conn) and not texted(conn) and not phone


async def test_no_answer_is_tried_three_times_and_then_said(srv, a, conn):
    plan(conn)
    put(a, COACH, "reviews.txt", "It is slow.")
    brain = hire(a)
    brain.fail = True

    async def down(*_, **__):
        brain.calls += 1
        from ahmad.brains import BrainError

        raise BrainError("down")

    brain.ask = down
    for minute in (0, 1, 15, 16, 30, 31, 45):
        await srv.run_agents(at(9, minute))
    assert brain.calls == 3 and held(conn) == [f"Your customer listener: {AGENT_SILENT}"]
    assert schedules.runs_today(conn, NOW) == 1


async def test_halted_or_paused_it_waits_and_a_stop_ends_one(srv, a, conn):
    plan(conn)
    put(a, COACH, "reviews.txt", "It is slow.")
    brain = hire(a, "Done.")
    for key in ("halt", "autonomy_paused"):
        set_state(conn, key, "1")
        await srv.run_agents(at(9))
        set_state(conn, key, "0")
    assert brain.calls == 0
    begun = asyncio.Event()

    async def slow(*_, **__):
        begun.set()
        await asyncio.Event().wait()

    brain.ask = slow
    run = asyncio.create_task(srv.run_agents(at(9)))
    await begun.wait()
    a.halt()
    await asyncio.wait_for(run, 5)
    set_state(conn, "halt", "0")
    brain.ask = None
    await srv.run_agents(at(9, 1))  # a stop is a stop
    assert not held(conn)


@pytest.fixture
def box(settings, monkeypatch):
    from pydantic import SecretStr

    settings.gmail_address, settings.gmail_app_password = "me@example.com", SecretStr("x" * 16)
    box = FakeImap(PEOPLE)
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", lambda *_, **__: box)
    return box


async def test_a_rule_to_ask_first_holds_and_a_yes_starts_it(srv, a, conn, box, phone):
    plan(conn, "promise-keeper")
    a.gate.rules_path.write_text("rules:\n- {said: x, kind: read.email, level: 3}\n", encoding="utf-8")
    brain = hire(a, "You owe Ann a call.")
    srv.used = datetime.now().astimezone()
    a.open = ("offer", "draft")
    await srv.run_agents(at(9))
    await srv.run_agents(at(9, 1))
    (n,) = a.gate.waiting()
    assert brain.calls == 0 and "Say: what's waiting." in held(conn)[0] and len(held(conn)) == 1
    assert a.open == ("offer", "draft") and schedules.waiting(conn) == {n}
    a.open = None
    await ask(a, "what's waiting")
    assert "carries on now" in (await ask(a, "yes"))[0]
    await srv.run_agents(at(9, 2))
    assert brain.calls == 1 and "You owe Ann a call." in held(conn)[-1]
    assert not schedules.waiting(conn) and schedules.runs_today(conn, NOW) == 1
    await srv.run_agents(at(9, 3))
    assert brain.calls == 1


async def test_a_no_ends_it(srv, a, conn, box):
    plan(conn, "promise-keeper")
    a.gate.rules_path.write_text("rules:\n- {said: x, kind: read.email, level: 3}\n", encoding="utf-8")
    brain = hire(a)
    await srv.run_agents(at(9))
    await ask(a, "what's waiting")
    await ask(a, "no")
    await srv.run_agents(at(9, 1))
    assert brain.calls == 0 and not schedules.waiting(conn) and not a.gate.waiting()


async def test_an_agent_that_asked_something_is_answered_by_name(srv, a, conn, brains):
    plan(conn, "private-tutor")
    brain = hire(a, "What is two plus two?", "Right.")
    await srv.run_agents(at(9))
    assert "To answer, start with: private tutor." in held(conn)[0]
    await ask(a, "what is a cat")  # not taken for an answer to it
    assert brain.calls == 1
    await ask(a, "private tutor, four")
    assert any("two plus two" in m["content"] for m in brain.seen[1])


async def test_it_is_set_changed_listed_stopped_and_undone(a, conn):
    conn.execute("DELETE FROM schedules")
    assert "None" in (await ask(a, "when do my agents run"))[0]
    said, _ = await ask(a, "run my deal coach every friday at 9")
    assert said == "Okay, your deal coach runs every Friday at 9 a.m."
    await ask(a, "run my deal coach every weekday at 7 pm")
    assert "every weekday at 7 p.m" in (await ask(a, "when do my agents run"))[0]
    await ask(a, "undo that")
    assert "every Friday at 9 a.m" in (await ask(a, "when do my agents run"))[0]
    await ask(a, "stop running my deal coach")
    assert "None" in (await ask(a, "when do my agents run"))[0]
    assert "already" in (await ask(a, "turn off my agents"))[0]
    await ask(a, "turn on my deal coach")
    assert "every Friday" in (await ask(a, "when do my agents run"))[0]
    assert "When?" in (await ask(a, "turn on my data analyst"))[0]


async def test_only_the_owner_sets_one_and_anybody_stops_it(a, conn):
    for how in ({}, {"texted": True}, {"call": True}):  # a limited phone
        for said in ("run my deal coach every friday at 9", "turn on my chief of staff"):
            assert (await ask(a, said, verified=False, **how))[0] == LAREE_UNVERIFIED
    await ask(a, "stop running my chief of staff", verified=False)
    assert [r["agent"] for r in schedules.rows(conn) if not r["off"]] == ["promise-keeper"]
    assert (await ask(a, "undo that", verified=False))[0] == LAREE_UNVERIFIED
    await ask(a, "undo that")
    assert not any(r["off"] for r in schedules.rows(conn))


@pytest.mark.parametrize(
    ("said", "want"),
    [
        ("run my deal coach every friday at 9", ("4", "09:00", False)),
        ("have my deal coach run at half past 5 pm every day", ("0123456", "17:30", False)),
        ("every monday at noon run my deal coach", ("0", "12:00", False)),
        ("run my deal coach every day at 9 in the evening", ("0123456", "21:00", False)),
        ("ask my deal coach every weekday at 8 to look at Acme", ("01234", "08:00", True)),
        ("run my deal coach every friday", skills.AGENT_TIME),
        ("run my deal coach monthly", skills.AGENT_DAYS),
        ("run my deal coach every month at 9", skills.AGENT_DAYS),
        ("run my deal coach every other friday at 9", skills.AGENT_DAYS),
        ("run my deal coach every monday and friday at 9", skills.AGENT_DAYS),
        ("run my deal coach every friday at 9 until june", skills.AGENT_DAYS),
        ("every friday at 9 run my deal coach until june", skills.AGENT_DAYS),
        ("run my deal coach every friday at 9 thirty", skills.WHICH_TIME),
        ("run my deal coach every friday at 9 at 10", skills.WHICH_TIME),
        ("every friday at 9 run my deal coach at 10", skills.WHICH_TIME),
        ("every friday at 9 ask my deal coach to look at Acme", ("4", "09:00", True)),
        ("ask my deal coach why deals die every friday at 5", None),
        ("run my deal coach", None),
    ],
)
def test_how_it_is_said(said, want):
    got = skills.match(normalise(said), raw=said)
    if isinstance(want, tuple):
        d = got.details
        assert (d["days"], d["at"], bool(d["request"])) == want and got.target == "deal-coach"
    else:
        assert (got and got.details["answer"]) == want


async def test_a_reminder_to_ask_one_stays_a_reminder(a, conn):
    before = schedules.rows(conn)
    assert "remind you" in (await ask(a, "remind me every weekday at 8 to ask my chief of staff"))[0]
    assert schedules.rows(conn) == before


async def test_a_question_for_a_regular_run_texts_but_does_not_ring(srv, a, conn, phone, monkeypatch):
    from ahmad import server
    from ahmad.policy import Action

    a.gate.rules_path.write_text("rules:\n- {said: x, kind: read.email, level: 3}\n", encoding="utf-8")
    sent, rung = [], []

    async def push(_s, urgent, about):
        sent.append(about)
        return 1

    async def ring(ids):
        rung.extend(ids)

    monkeypatch.setattr(notify, "push", push)
    monkeypatch.setattr(server.ringer, "configured", lambda s: True)
    monkeypatch.setattr(srv, "ring_owner", ring)
    plan(conn, "promise-keeper")
    await srv.run_agents(at(9))
    assert not held(conn)
    conn.execute("UPDATE approvals SET created='2020-01-01T00:00:00+00:00'")
    await srv.send_alerts()
    assert len(sent) == 1 and "promise keeper" in sent[0] and not rung
    await a.gate.run(Action("read.email", "inbox", summary="look at your mail"))
    conn.execute("UPDATE approvals SET created='2020-01-01T00:00:00+00:00', alerted=NULL")
    await srv.send_alerts()
    await until(lambda: rung)
    assert len(rung) == 1


def ask_first(a, *kinds):
    rules = "".join(f"- {{said: x, kind: {k}, level: 3}}\n" for k in kinds)
    a.gate.rules_path.write_text(f"rules:\n{rules}", encoding="utf-8")


def open_kinds(a):
    return [a.gate.kind_of(n) for n in a.gate.waiting()]


async def say_yes(a):
    await ask(a, "what's waiting")
    return (await ask(a, "yes"))[0]


async def test_what_was_allowed_for_one_day_is_not_used_on_the_next(srv, a, conn, box, monkeypatch):
    async def today(address, action):
        return "Dentist at 10."

    monkeypatch.setattr("ahmad.agenda.answer", today)
    ask_first(a, "read.email", "read.calendar")
    plan(conn, "chief-of-staff")
    brain = hire(a, "Quiet day.", "Quiet day.")
    for day in (0, 1):
        await srv.run_agents(at(9, days=day))
        assert open_kinds(a) == ["read.email"]
        await say_yes(a)
        await srv.run_agents(at(9, 1, days=day))
        assert open_kinds(a) == ["read.calendar"] and brain.calls == day
        await say_yes(a)
        await srv.run_agents(at(9, 2, days=day))
        assert brain.calls == day + 1


async def test_a_question_left_open_does_not_cost_the_next_day(srv, a, conn, box):
    ask_first(a, "read.email")
    plan(conn, "promise-keeper")
    hire(a, "All kept.")
    await srv.run_agents(at(9))
    (old,) = a.gate.waiting()
    await srv.run_agents(at(9, days=1))
    (new,) = a.gate.waiting()
    assert new != old and schedules.waiting(conn) == {new}


async def test_a_yes_to_the_same_question_asked_another_way_counts(srv, a, conn, box):
    ask_first(a, "read.email")
    plan(conn, "promise-keeper")
    brain = hire(a, "All kept.")
    await srv.run_agents(at(9))
    await ask(a, "ask my promise keeper what I promised")
    assert "carries on now" in (await ask(a, "yes"))[0]
    await srv.run_agents(at(9, 1))
    assert brain.calls == 1 and not a.gate.waiting()


@pytest.mark.parametrize(
    "said", ["stop running my promise keeper", "run my promise keeper every day at 6 am"]
)
async def test_its_question_goes_when_it_is_stopped_or_changed(srv, a, conn, box, said):
    ask_first(a, "read.email")
    plan(conn, "promise-keeper")
    await srv.run_agents(at(9))
    assert a.gate.waiting()
    await ask(a, said)
    assert not a.gate.waiting()


async def test_one_that_breaks_is_tried_again_and_said(srv, a, conn, monkeypatch):
    plan(conn)

    async def breaks(*_):
        raise RuntimeError("x")

    monkeypatch.setattr(a, "agent_unasked", breaks)
    for minute in (0, 15, 30, 45):
        await srv.run_agents(at(9, minute))
    (said,) = held(conn)
    assert said.startswith("Your customer listener: ") and "went wrong" in said


async def test_a_long_answer_without_a_piece_is_no_file(srv, a, conn, phone):
    await srv._hand_over("x" * (notify.MAX_TEXT + 1), "")
    assert not phone and len(texted(conn)) == 1


async def test_a_yes_that_was_not_used_is_no_yes_for_the_next_day(srv, a, conn, box):
    ask_first(a, "read.email")
    plan(conn, "promise-keeper")
    brain = hire(a)
    await srv.run_agents(at(9))
    await say_yes(a)
    set_state(conn, "autonomy_paused", "1")
    await srv.run_agents(at(9, 1))
    set_state(conn, "autonomy_paused", "0")
    await srv.run_agents(at(9, days=1))
    assert brain.calls == 0 and open_kinds(a) == ["read.email"]


async def test_a_yes_for_a_run_that_is_then_stopped_is_gone(srv, a, conn, box):
    ask_first(a, "read.email")
    plan(conn, "promise-keeper")
    await srv.run_agents(at(9))
    await say_yes(a)
    await ask(a, "stop running my promise keeper")
    assert not a.skills.allowed("promise-keeper", "read.email")


@pytest.mark.parametrize(("back", "runs"), [(at(0, 5, days=1), 1), (at(7, days=1), 1), (at(8, days=1), 2)])
async def test_a_new_try_is_not_made_the_next_day_but_said(srv, a, conn, monkeypatch, back, runs):
    plan(conn)
    tries = []

    async def breaks(*_):
        tries.append(1)
        raise RuntimeError("x")

    monkeypatch.setattr(a, "agent_unasked", breaks)
    await srv.run_agents(at(23, 50))
    await srv.run_agents(back)
    await srv.run_agents(back + timedelta(minutes=1))
    assert len(tries) == runs and held(conn) == [
        "Your customer listener didn't finish its last run. " + ASK_AGAIN
    ]


def broken(a, monkeypatch, then=None):
    """Every run breaks. Gives the names of those that were run."""
    ran = []

    async def breaks(name, _request):
        ran.append(name)
        if then:
            then()
        raise RuntimeError("x")

    monkeypatch.setattr(a, "agent_unasked", breaks)
    return ran


async def test_one_that_is_busy_for_the_owner_waits_and_a_pause_meanwhile_holds(srv, a, conn):
    plan(conn, "app-builder")
    brain = hire(a, "Done.")
    async with a.agent_busy["app-builder"]:
        await asyncio.wait_for(srv.run_agents(at(9)), 5)
        set_state(conn, "autonomy_paused", "1")
    await srv.run_agents(at(9, 1))
    assert brain.calls == 0
    set_state(conn, "autonomy_paused", "0")
    await srv.run_agents(at(9, 2))
    assert brain.calls == 1


async def test_a_regular_lesson_does_not_take_over_what_was_talked_about(srv, a, conn):
    plan(conn, "private-tutor")
    hire(a, "What is two plus two?", "Right.")
    a._remember(a.epoch, "write a post", "Here it is.", True, about_laree="# Post")
    before = list(a.history)
    await srv.run_agents(at(9))
    assert list(a.history) == before
    await ask(a, "start fresh")
    await ask(a, "private tutor, four")
    assert not any("two plus two" in m["content"] for m in a.brains["agent"].seen[1])


async def test_each_goes_by_the_time_it_is_when_its_turn_comes(srv, a, conn, monkeypatch):
    clock = [at(23, 59)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    plan(conn, "app-builder")
    plan(conn, "red-team", when="08:01")
    ran = broken(a, monkeypatch, lambda: clock.__setitem__(0, at(0, 3, days=1)))
    monkeypatch.setattr("ahmad.server.datetime", Clock)
    await srv.run_agents()
    assert ran == ["app-builder"]


async def test_a_new_schedule_does_not_take_over_the_tries_of_the_old_one(srv, a, conn, monkeypatch):
    plan(conn)
    ran = broken(a, monkeypatch)
    await srv.run_agents(at(9))
    conn.execute("UPDATE schedules SET at='17:00', last=''")
    await srv.run_agents(at(9, 20))
    assert len(ran) == 1 and not held(conn)


async def test_tries_count_on_over_a_question(srv, a, conn, box):
    ask_first(a, "read.email")
    plan(conn, "promise-keeper")
    brain = hire(a)
    brain.fail = True

    async def down(*_, **__):
        from ahmad.brains import BrainError

        brain.calls += 1
        raise BrainError("down")

    brain.ask = down
    for minute in (0, 20, 40):
        await srv.run_agents(at(9, minute))
        await say_yes(a)
        await srv.run_agents(at(9, minute + 1))
    assert brain.calls == 3 and not srv.again and AGENT_SILENT in held(conn)[-1]


async def test_a_no_ends_the_tries_too(srv, a, conn, box):
    ask_first(a, "read.email")
    plan(conn, "promise-keeper")
    srv.again["promise-keeper"] = (1, at(9), ("0123456", "08:00", ""))
    conn.execute("UPDATE schedules SET last=?", (TODAY,))
    await srv.run_agents(at(9, 20))
    await ask(a, "what's waiting")
    await ask(a, "no")
    await srv.run_agents(at(9, 40))
    assert not a.gate.waiting() and not srv.again


async def test_nothing_comes_between_the_look_and_the_run(srv, a, conn):
    plan(conn, "app-builder")
    brain = hire(a, "One.", "Two.")
    run = asyncio.create_task(srv.run_agents(at(9)))
    asked = a._work_as(agents.BY_NAME["app-builder"], "a timer", [], False, None)
    await asyncio.gather(run, asyncio.create_task(asked))
    assert agents.SCHEDULED in brain.seen[0][-1]["content"]


async def test_a_pause_while_it_waits_behind_the_owners_jobs_holds(srv, a, conn):
    plan(conn, "app-builder")
    brain = hire(a, "One.")
    lock = a.agent_busy["app-builder"]
    await lock.acquire()

    async def owners():
        async with lock:
            await asyncio.sleep(0.05)

    jobs = [asyncio.create_task(owners())]
    await asyncio.sleep(0)
    lock.release()  # free for a moment, with the owner's next job in line
    assert not lock.locked()
    jobs.append(asyncio.create_task(srv.run_agents(at(9))))
    await asyncio.sleep(0.01)
    set_state(conn, "autonomy_paused", "1")
    await asyncio.gather(*jobs)
    assert brain.calls == 0 and schedules.due(schedules.rows(conn)[0], at(9))
