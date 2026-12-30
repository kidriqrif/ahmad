import asyncio
import itertools
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from ahmad import laptop, mail, skills
from ahmad.core import callctl, store
from ahmad.intents import normalise
from ahmad.policy import Failed, Gate
from ahmad.server import Server

BASE = datetime(2026, 11, 29, 15, 0).astimezone()  # 3 pm


def m(said):
    return skills.match(normalise(said), BASE, said)


@pytest.mark.parametrize(
    ("said", "kind"),
    [
        ("what time is it", "read.time"),
        ("What's the time?", "read.time"),
        ("what's the date today", "read.time"),
        ("what's the weather like", "read.weather"),
        ("is it going to rain", "read.weather"),
        ("what's the temperature?", "read.weather"),
        ("what's the temperature outside", "read.weather"),
        ("what's the temperature in Singapore", "read.weather"),
        ("what's the temperature in the oven", None),
        ("how hot is it today", "read.weather"),
        ("what is today's temperature", "read.weather"),
        ("what's the temperature like", "read.weather"),
        ("what temperature should I bake chicken at", None),
        ("how hot is the sun", None),
        ("search for best chicken rice", "read.web"),
        ("look up the MRT map", "read.web"),
        ("what reminders do I have", "read.reminders"),
        ("cancel my reminders", "organise.reminders"),
        ("tell me about the history of weather forecasting in the twentieth century please", None),
        ("how are you", None),
    ],
)
def test_match_kinds(said, kind):
    a = m(said)
    assert (a.kind if a else None) == kind


@pytest.mark.parametrize(
    ("said", "delta", "confirm"),
    [
        ("set a timer for 5 minutes", timedelta(minutes=5), "Okay, 5 minute timer, starting now."),
        ("timer for ten seconds", timedelta(seconds=10), "Okay, 10 second timer, starting now."),
        ("set a 2 hour timer", timedelta(hours=2), "Okay, 2 hour timer, starting now."),
        (
            "remind me in 20 minutes to stretch",
            timedelta(minutes=20),
            "Okay, I'll remind you to stretch in 20 minutes.",
        ),
        (
            "remind me to call my mum in an hour",
            timedelta(hours=1),
            "Okay, I'll remind you to call your mum in 1 hour.",
        ),
        (
            "remind me in half an hour to eat",
            timedelta(minutes=30),
            "Okay, I'll remind you to eat in 30 minutes.",
        ),
    ],
)
def test_relative_reminders(said, delta, confirm):
    a = m(said)
    assert a.kind == "self.reminder"
    assert a.details["due"] - BASE == delta
    assert a.details["confirm"] == confirm


@pytest.mark.parametrize(
    ("said", "due"),
    [
        ("remind me at 7 pm to call mum", datetime(2026, 11, 29, 19, 0)),
        ("remind me to call mum at 7:30 p.m.", datetime(2026, 11, 29, 19, 30)),
        ("remind me to call mum at 7", datetime(2026, 11, 29, 19, 0)),  # next 7 after 3 pm
        ("remind me to call mum at 9 am", datetime(2026, 11, 30, 9, 0)),  # already past today
        ("remind me tomorrow at 2 pm to pay rent", datetime(2026, 11, 30, 14, 0)),
    ],
)
def test_clock_reminders(said, due):
    a = m(said)
    assert a.details["due"].replace(tzinfo=None) == due


async def test_reminder_lifecycle(settings, conn):
    sk = skills.Skills(settings, conn, None)
    gate = Gate(conn, settings.ahmad_home / "autonomy.yaml")
    sk.register(gate)
    past = skills.match(
        "remind me in 1 minute to stretch", datetime.now().astimezone() - timedelta(minutes=5)
    )
    assert "which has passed" in (await gate.run(past)).text  # never set for a time already gone
    conn.execute(  # one that came due while nothing was listening
        "INSERT INTO reminders(due, text, created) VALUES (?,?,?)",
        (store.now(-timedelta(minutes=4)), "Reminder: stretch.", store.now()),
    )
    await gate.run(skills.match("remind me in 1 hour to eat"))
    assert "2" in (await gate.run(skills.match("what reminders do i have"))).text

    srv = Server(settings, conn, assistant=SimpleNamespace(), owner_sid="S-1-0-0")
    assert await srv.deliver_due() == 0  # no frontend connected: held

    class Closed:
        def is_closing(self):
            return True

    srv.clients.add(Closed())
    assert await srv.deliver_due() == 0  # its frontend went away mid-send: still due
    srv.clients.clear()

    sent = []

    class W:
        def is_closing(self):
            return False

        def write(self, b):
            sent.append(b)

        async def drain(self):
            pass

    srv.clients.add(W())
    assert await srv.deliver_due() == 1
    assert b"I missed this one earlier. Reminder: stretch." in sent[0]
    assert await srv.deliver_due() == 0  # delivered once
    assert (await gate.run(skills.match("cancel my reminders"))).text == "Okay, cancelled 1."


@pytest.mark.parametrize(
    ("said", "what"),
    [
        ("How much battery does my laptop have left?", "battery"),
        ("hey ahmad, what's my battery at", "battery"),
        ("am I plugged in", "battery"),
        ("how much RAM is free", "memory"),
        ("how much disk space do I have left on my laptop", "disk"),
        ("how long has my laptop been on", "uptime"),
        ("what are my laptop specs", "specs"),
        ("which version of Windows am I on", "specs"),
        ("how's my laptop doing", "status"),
        ("how do I save battery", None),
        ("how much memory does an elephant have", None),
        ("what laptop should I buy", None),
        ("how much space is there between the planets", None),
        ("what's my CPU temperature", None),
    ],
)
def test_questions_about_the_laptop(said, what):
    a = m(said)
    assert (a.details["what"] if a and a.kind == "read.laptop" else None) == what
    assert what or a is None  # the rest go to a brain, not to another skill


@pytest.mark.parametrize(
    ("ac", "flag", "percent", "seconds", "said"),
    [
        (1, 1, 99, 0xFFFFFFFF, "Battery's at 99 percent, and you're plugged in."),
        (0, 0, 45, 7800, "Battery's at 45 percent, with about 2 hours and 10 minutes left."),
        (0, 0, 45, 0xFFFFFFFF, "Battery's at 45 percent, and you're not plugged in."),
        (1, 128, 255, 0xFFFFFFFF, "This computer has no battery."),
        (255, 255, 255, 0xFFFFFFFF, "I can't read the battery right now."),
        (0, 0, 255, 0xFFFFFFFF, "I can't read the battery right now."),
    ],
)
def test_battery_answers(monkeypatch, ac, flag, percent, seconds, said):
    monkeypatch.setattr(laptop, "_power", lambda: laptop._Power(ac, flag, percent, 0, seconds, 0))
    assert laptop.read("battery") == said


def test_windows_answers_about_this_machine():  # the real calls, not stand-ins
    assert "gigabytes of memory is in use" in laptop.read("memory")
    assert "gigabytes are free out of" in laptop.read("disk")
    assert laptop.read("uptime").startswith("Windows has been running for ")
    assert " running Windows 1" in laptop.read("specs") and "(R)" not in laptop.read("specs")
    assert laptop.read("status").count(".") >= 4


async def test_cancelling_keeps_timers_and_reminders_apart(settings, conn):
    gate = Gate(conn, settings.ahmad_home / "autonomy.yaml")
    sk = skills.Skills(settings, conn, None)
    sk.register(gate)

    async def say(said):
        return (await gate.run(skills.match(said))).text

    for said in ("set a timer for 5 minutes", "set a timer for 1 hour", "remind me in 2 hours to eat"):
        await say(said)
    assert (await say("cancel the timer")).endswith(
        "I haven't cancelled any. Say cancel all my timers to cancel them all."
    )
    assert await say("cancel all my timers") == "Okay, cancelled 2."
    assert [r["text"] for r in sk.pending()] == ["Reminder: eat."]
    assert (await gate.undo()).text == "Okay, I've brought back 2."
    assert len(sk.pending()) == 3
    assert await say("cancel my reminder") == "Okay, cancelled 1."
    assert len(sk.pending()) == 2


async def test_held_answers_are_not_reminders(settings, conn):
    srv = Server(settings, conn, assistant=SimpleNamespace(), owner_sid="S-1-0-0")
    srv.hold("Answer to your text: the pin")
    srv.hold("Your main drive is nearly full: only 3 gigabytes are free.")
    sk = skills.Skills(settings, conn, None)
    assert await sk.list_reminders(skills.Action("read.reminders")) == "You've got nothing coming up."
    for which in ("reminders", "timers"):
        await sk.cancel_reminders(skills.Action("organise.reminders", target=which))
    assert conn.execute("SELECT count(*) FROM reminders WHERE cancelled IS NULL").fetchone()[0] == 2


@pytest.mark.parametrize(
    ("said", "due", "task"),
    [
        ("remind me in 1 hour and 30 minutes to leave", datetime(2026, 11, 29, 16, 30), "leave"),
        ("remind me to leave in an hour and a half", datetime(2026, 11, 29, 16, 30), "leave"),
        ("remind me in one hour and half to leave", datetime(2026, 11, 29, 16, 30), "leave"),
        (
            "remind me in an hour and half the team to call",
            datetime(2026, 11, 29, 16, 0),
            "and half the team to call",
        ),
        ("remind me 10 minutes from now to stretch", datetime(2026, 11, 29, 15, 10), "stretch"),
        ("remind me forty five minutes from now to stretch", datetime(2026, 11, 29, 15, 45), "stretch"),
        ("remind me forty five days from now to stretch", datetime(2027, 1, 13, 9, 0), "stretch"),
        (
            "remind me to plan the next 3 days 10 minutes from now",
            datetime(2026, 11, 29, 15, 10),
            "plan the next 3 days",
        ),
        (
            "remind me to book a hotel for 2 weeks 2 days from now",
            datetime(2026, 12, 1, 9, 0),
            "book a hotel for 2 weeks",
        ),
        # a whole task and a whole delay, not one amount of time cut in two
        (
            "remind me to reply within 2 days 10 minutes from now",
            datetime(2026, 11, 29, 15, 10),
            "reply within 2 days",
        ),
        (
            "remind me to take 2 pills a day 2 hours from now",
            datetime(2026, 11, 29, 17, 0),
            "take 2 pills a day",
        ),
        ("remind me in a week a second opinion", datetime(2026, 12, 6, 9, 0), "a second opinion"),
        ("remind me to make a point 10 minutes from now", datetime(2026, 11, 29, 15, 10), "make a point"),
        (
            "remind me to pay him a hundred 10 minutes from now",
            datetime(2026, 11, 29, 15, 10),
            "pay him a hundred",
        ),
        (
            "remind me to pack food for forty five days 3 hours from now",
            datetime(2026, 11, 29, 18, 0),
            "pack food for forty five days",
        ),
        (
            "remind me to pack food for twenty one days 3 hours from now",
            datetime(2026, 11, 29, 18, 0),
            "pack food for twenty one days",
        ),
        ("remind me to pay him a hundred a week from now", datetime(2026, 12, 6, 9, 0), "pay him a hundred"),
        ("remind me in an hour quarter finals start", datetime(2026, 11, 29, 16, 0), "quarter finals start"),
        ("remind me tomorrow to call mum at 5 pm", datetime(2026, 11, 30, 17, 0), "call mum"),
        ("remind me at 5 pm to call mum tomorrow", datetime(2026, 11, 30, 17, 0), "call mum"),
        (
            "remind me in 20 minutes to text sam about dinner on friday",
            datetime(2026, 11, 29, 15, 20),
            "text sam about dinner on friday",
        ),
        ("remind me at 5 to buy the friday paper", datetime(2026, 11, 29, 17, 0), "buy the friday paper"),
        ("remind me to buy the friday paper at 5", datetime(2026, 11, 29, 17, 0), "buy the friday paper"),
        ("remind me at 5 to prepare for next week", datetime(2026, 11, 29, 17, 0), "prepare for next week"),
    ],
)
def test_time_words_set_the_time_and_leave_the_task(said, due, task):
    a = m(said)
    assert (a.details["due"].replace(tzinfo=None), a.details["text"]) == (due, f"Reminder: {task}.")


@pytest.mark.parametrize(
    "said",
    [
        "remind me tonight at 8 every day to take my pills",
        "remind me this evening at 7 every day to eat",
        "remind me to take my pills every day tonight at 8",
        "remind me to go on tuesday week at 9 pm",
        "remind me to eat on christmas day at 5",
        "remind me to call mum at 5 next week",
        "remind me every other day at 8 to run",
        "remind me every 2 hours to drink water",
        "remind me every weekend at 8 to run",
        "remind me every month to pay rent",
        "remind me every monday and wednesday at 8 to run",
        "remind me to run at 8 every monday and every friday",
        "remind me every monday to friday at 8 to run",
        "remind me every monday morning to friday at 8 to run",
        "remind me every monday at 8 and every tuesday at 9 to run",
        "remind me every day at 8 until friday to run",
        "remind me every day at 8 for two weeks to run",
        "remind me to run every day at 8 except sunday",
        "remind me every day at 8 starting tomorrow to run",
        "remind me every day from monday at 8 to run",
        "remind me in 10 minutes to run every day",
        "remind me every day next week at 8 to run",
        "call me every other day at 8",
    ],
)
def test_days_and_repeats_that_cannot_be_set_are_refused_not_guessed(said):
    a = m(said)
    assert (a.kind, a.details["answer"]) == ("read.calc", skills.WHICH_DAYS)


@pytest.mark.parametrize(
    "said",
    [
        "remind me at 5 to eat every day at 8",
        "remind me every day at 8 and 9 to eat",
        "remind me to take pills every day at 8 am and 8 pm",
        "remind me every day on friday at 8 to eat",
        "remind me at 9 to call about dinner every evening",
        "remind me every day at midnight to sleep",
        "remind me every night at 12 to sleep",
    ],
)
def test_a_repeat_whose_time_can_be_read_two_ways_is_not_guessed(said):
    assert m(said).details["answer"] in (skills.WHICH_TIME, skills.SAY_FIRST)


@pytest.mark.parametrize(
    "said",
    [
        # found by review: each of these was set, at a wrong time, on wrong days or for no one's request
        "remind me every day of the week at 8 to stretch",
        "remind me every friday at eight to stretch",
        "remind me every friday at quarter past 8 to stretch",
        "remind me every friday by 5 to pay rent",
        "remind me every day at half 8 to stretch",
        "remind me every day around 8 to stretch",
        "remind me every friday in december at 8 to stretch",
        "remind me every day to take pills at 8 and 9",
        "remind me every day to stretch at 8 and eat at 9",
        "remind me every day but friday at 8 to stretch",
        "remind me every weekday at 8 not friday to stretch",
        "remind me every weekday at 8 other than friday to stretch",
        "remind me every friday at 8 fortnightly to pay",
        "remind me every friday once a month at 8 to pay",
        "remind me every friday of the month at 8 to pay",
        "remind me every friday at 8 through december to run",
        "remind me every friday at 8 up to christmas to run",
        "remind me every day at 8 am 1 pm and 8 pm to take pills",
        "remind me every day at 8 also at 10 to pray",
        "remind me every day three times a day to drink",
        "remind me at 6 pm to tell the kids to brush their teeth every day",
        "remind me at 5 to ask if the bus runs on sundays",
        "remind me to tell sam we meet every monday at 8",
        "remind me at 6 pm to subscribe to the new york times daily",
        "remind me at 6 to call mum not every day",
        "remind me to call mum at 6 as i do every day",
        "call me at 6 about the bus that runs every day",
        "remind me to run every friday at 8 fortnightly",
        "remind me to take pills every day at 8 am and 1 pm",
        "remind me every friday at 8 to pay rent fortnightly",
        "remind me every day at 8 to take pills for a fortnight",
        "remind me every friday at 8 to pay rent monthly",
        "remind me every day at 8 to take pills twice a day",
        "remind me every monday at 8 on alternate weeks to run",
        "remind me to swim every monday and run every friday at 7 am",
        "remind me to take the bins out on mondays and the recycling on thursdays at 8 pm",
        "remind me every friday to pay rent and every monday to run",
        "call me every monday about rent and every friday about pay at 9",
        "remind me to call mum 8 every day",
        "remind me every day to call mum 7 30",
        "remind me to take pills at noon and midnight every day",
        "remind me to stretch 8 and 9 every day",
        "remind me every day at 8 am to take pills and 8 pm",
        "remind me every day at 8 am to take pills and noon",
        "remind me every day at noon to take pills and at midnight",
        "remind me every day at 8 to run and 9 to eat",
        "remind me every day at 8 to stretch up to friday",
        "remind me every day at 8 to stretch for the next few days",
        "remind me every day at 8 to stretch in january",
        "remind me every day at 8 to stretch during ramadan",
        "remind me every day at 8 to stretch as of monday",
        "remind me every day at 8 to stretch from the 5th",
        # these came once, on the wrong day, before there were repeats
        "remind me to run every day except sunday at 8",
        "remind me to run every day but sunday at 8",
        "remind me to run every day other than sunday at 8",
        "remind me to pay every other friday at 8",
        "remind me to pay every first friday at 8",
        "remind me to run every working day at 8",
        "remind me to run every day for 2 weeks at 8",
    ],
)
def test_a_repeat_that_is_not_clear_sets_nothing(said):
    a = m(said)
    assert a is None or a.kind == "read.calc", a.details


DAILY, WEEKDAYS = "0123456", "01234"


@pytest.mark.parametrize(
    ("said", "repeat", "due", "confirm"),
    [  # it is Sunday, 3 pm
        ("remind me every weekday at 8 to stretch", WEEKDAYS, (30, 8), "stretch every weekday at 8 a.m."),
        (
            "remind me to stretch every weekday morning at 8",
            WEEKDAYS,
            (30, 8),
            "stretch every weekday at 8 a.m.",
        ),
        ("remind me every day at 5 to eat", DAILY, (29, 17), "eat every day at 5 p.m."),
        ("remind me at noon every day to eat", DAILY, (30, 12), "eat every day at noon."),
        ("remind me to take pills every day at 8", DAILY, (30, 8), "take pills every day at 8 a.m."),
        (
            "remind me daily to take pills",
            DAILY,
            (30, 9),
            "take pills every day at 9 a.m., as you gave no time.",
        ),
        ("remind me to take pills every night at 9", DAILY, (29, 21), "take pills every day at 9 p.m."),
        ("remind me every single day at 7 pm to eat", DAILY, (29, 19), "eat every day at 7 p.m."),
        ("remind me to pay every monday morning at 9", "0", (30, 9), "pay every Monday at 9 a.m."),
        ("remind me every fry day at 6 pm to pay", "4", (34, 18), "pay every Friday at 6 p.m."),
        (
            "remind me to put out the bins on mondays at 8 pm",
            "0",
            (30, 20),
            "put out the bins every Monday at 8 p.m.",
        ),
        ("remind me mondays at 8 to pay", "0", (30, 8), "pay every Monday at 8 a.m."),
        ("remind me weekdays at 8 to run", WEEKDAYS, (30, 8), "run every weekday at 8 a.m."),
        (
            "remind me to run every weekday at half past 6",
            WEEKDAYS,
            (30, 6),
            "run every weekday at 6:30 a.m.",
        ),
        ("remind me at half past 8 on mondays to run", "0", (30, 8), "run every Monday at 8:30 a.m."),
        ("remind me every sunday at 2 pm to rest", "6", (36, 14), "rest every Sunday at 2 p.m."),
        ("remind me every sunday at 4 pm to rest", "6", (29, 16), "rest every Sunday at 4 p.m."),
        (
            "remind me to write my daily report every weekday at 5",
            WEEKDAYS,
            (30, 17),
            "write your daily report every weekday at 5 p.m.",
        ),
        (
            "remind me to go to friday prayers every friday at 12 45",
            "4",
            (34, 12),
            "go to friday prayers every Friday at 12:45 p.m.",
        ),
    ],
)
def test_a_repeat_is_set_for_its_first_time_to_come(said, repeat, due, confirm):
    a = m(said)
    first = a.details["due"].replace(tzinfo=None, minute=0) - datetime(2026, 11, 1)
    assert (first.days + 1, first.seconds // 3600) == due and a.details["repeat"] == repeat
    assert a.details["confirm"] == f"Okay, I'll remind you to {confirm}"


@pytest.mark.parametrize(
    ("said", "text", "when"),
    [
        ("wake me up every weekday at 6 30", "Call: to wake you up.", "every weekday at 6:30 a.m."),
        ("call me every friday at 9 about the dentist", "Call: about the dentist.", "every Friday at 9 a.m."),
        ("call me every day at 7 pm", "Call: as you asked.", "every day at 7 p.m."),
    ],
)
def test_a_call_can_repeat(said, text, when):
    a = m(said)
    assert a.details["call"] and a.details["repeat"] and a.details["text"] == text
    assert when in a.details["confirm"]


async def test_a_repeat_that_waited_past_its_time_is_set_for_the_next(settings, conn):
    sk = skills.Skills(settings, conn, None)
    a = skills.match("remind me every day at 8 to run")
    a.details |= {
        "due": datetime.now(UTC) - timedelta(minutes=2),
        "made": datetime.now(UTC) - timedelta(hours=1),
    }
    assert await sk.add_reminder(a) == "Okay, I'll remind you to run every day at 8 a.m."
    (r,) = sk.pending()
    assert r["repeat"] == DAILY and store.now() < r["due"] < store.now(timedelta(days=1))


def repeats(conn, text="Reminder: run.", ago=timedelta(minutes=1), call=0, repeat=DAILY):
    at, made = store.now(-ago), store.now(-ago - timedelta(days=1))
    sql = "INSERT INTO reminders(due, text, created, call, repeat) VALUES (?,?,?,?,?)"
    return conn.execute(sql, (at, text, made, call, repeat)).lastrowid


@pytest.mark.parametrize(
    ("ago", "spoken"),
    [
        (timedelta(minutes=1), "Reminder: run."),
        (timedelta(days=1, minutes=1), "Reminder: run."),  # yesterday's was missed, but today's is now
        (timedelta(days=5, hours=3), "I missed this one earlier. Reminder: run."),  # once, not five times
    ],
)
async def test_a_repeat_is_said_once_and_comes_again(settings, conn, monkeypatch, ago, spoken):
    srv = Server(settings, conn, assistant=SimpleNamespace(), owner_sid="S-1-0-0")
    lines = []

    async def send(_writer, msg):
        lines.append(msg["text"])
        return took[0]

    monkeypatch.setattr(srv, "send", send)
    n, took = repeats(conn, ago=ago), [True]
    assert await srv.deliver_due() == 0  # nobody is there: held, and still one row
    srv.clients.add(object())
    took[0] = False
    assert await srv.deliver_due() == 0 and lines == [spoken]
    assert conn.execute("SELECT count(*) FROM reminders").fetchone()[0] == 1
    took[0] = True
    assert await srv.deliver_due() == 1 and lines == [spoken] * 2
    assert await srv.deliver_due() == 0
    (r,) = skills.Skills(settings, conn, None).pending()
    assert r["id"] == n and store.now() < r["due"] < store.now(timedelta(days=1))
    (copy,) = conn.execute("SELECT * FROM reminders WHERE delivered IS NOT NULL").fetchall()
    assert copy["repeat"] == "" and copy["due"] > copy["created"]  # the recap counts it


async def test_a_repeat_said_slowly_does_not_skip_the_one_that_came_due_meanwhile(settings, conn):
    srv = Server(settings, conn, assistant=SimpleNamespace(), owner_sid="S-1-0-0")
    n = repeats(conn, ago=timedelta(days=1, minutes=1))
    yesterday = conn.execute("SELECT * FROM reminders").fetchone()
    srv._this_time(
        dict(yesterday) | {"was": yesterday["due"]}
    )  # picked before today's came due, taken by the laptop after
    assert conn.execute("SELECT due FROM reminders WHERE id=?", (n,)).fetchone()["due"] <= store.now()


async def test_a_repeat_brought_back_while_another_was_said_waits_for_its_next_time(
    settings, conn, monkeypatch
):
    srv = Server(settings, conn, assistant=SimpleNamespace(), owner_sid="S-1-0-0")
    srv.clients.add(object())
    repeats(conn, "Reminder: first.", timedelta(seconds=90), repeat="")
    n, said = repeats(conn, "Reminder: second."), []

    async def send(_writer, msg):
        said.append(msg["text"])
        later = store.now(timedelta(days=1))  # what cancelling it and "undo that" leave
        conn.execute("UPDATE reminders SET due=? WHERE id=?", (later, n))
        return True

    monkeypatch.setattr(srv, "send", send)
    assert await srv.deliver_due() == 1 and len(said) == 1 and "first" in said[0]
    conn.execute("UPDATE reminders SET due=? WHERE id=?", (store.now(-timedelta(minutes=1)), n))
    srv.clients.add(object())
    assert await srv.deliver_due() == 1 and len(said) == 2  # brought back between two frontends
    due = conn.execute("SELECT due FROM reminders WHERE id=?", (n,)).fetchone()[0]
    assert due > store.now(timedelta(hours=23))


async def test_a_repeat_said_just_before_a_crash_is_not_said_again(settings, conn, monkeypatch):
    srv = Server(settings, conn, assistant=SimpleNamespace(), owner_sid="S-1-0-0")
    srv.clients.add(object())
    said = []

    async def send(_writer, msg):
        return not said.append(msg["text"])

    def crash(_):
        raise SystemExit

    monkeypatch.setattr(srv, "send", send)
    monkeypatch.setattr(srv, "_settled", crash)
    repeats(conn)
    with pytest.raises(SystemExit):
        await srv.deliver_due()
    assert await srv.deliver_due() == 0 and len(said) == 1


@pytest.fixture
def several(settings, conn):
    sk = skills.Skills(settings, conn, None)
    soon = -timedelta(hours=1)
    for text, call, repeat in (
        ("Reminder: take your pills.", 0, DAILY),
        ("Reminder: call mum.", 0, ""),
        ("Call: to wake you up.", 1, WEEKDAYS),
        ("Call: about the dentist.", 1, ""),
        ("Your 5 minute timer is done.", 0, ""),
    ):
        repeats(conn, text, soon, call, repeat)
    return sk


@pytest.mark.parametrize(
    ("said", "gone"),
    [
        ("cancel my reminder to take pills", "Reminder: take your pills."),
        ("Cancel my reminder to take my pills, please.", "Reminder: take your pills."),
        ("stop reminding me to take my pills", "Reminder: take your pills."),
        ("don't remind me to take my pills any more", "Reminder: take your pills."),
        ("can you cancel my reminder to take pills", "Reminder: take your pills."),
        ("stop reminding me to take my pills every day", "Reminder: take your pills."),
        ("cancel the reminder about mum", "Reminder: call mum."),
        ("stop calling me every day", "Call: to wake you up."),  # said of weekdays too
        ("stop calling me every weekday", "Call: to wake you up."),
        ("cancel my repeating call", "Call: to wake you up."),
        ("stop waking me up", "Call: to wake you up."),
        ("cancel my daily wake up call", "Call: to wake you up."),
        ("cancel my call about the dentist", "Call: about the dentist."),
    ],
)
async def test_one_of_several_is_cancelled_by_what_it_is_about(several, conn, said, gone):
    out = await several.cancel_reminders(m(said))
    assert out.startswith("Okay, cancelled: ")
    assert [r["text"] for r in conn.execute("SELECT text FROM reminders WHERE cancelled IS NOT NULL")] == [
        gone
    ]


@pytest.mark.parametrize(
    ("said", "answer"),
    [
        ("cancel my reminder to feed the cat", "I couldn't find that reminder"),
        ("cancel my reminder about the", "I couldn't find that reminder"),
        ("cancel my call to mum", "I couldn't find that call"),
        ("cancel my weekly reminder", "I couldn't find that reminder"),
        ("stop reminding me to take my pills every sunday", "I couldn't find that reminder"),
        ("cancel my reminder about the reminder", "I couldn't find that reminder"),
        ("cancel my wake up call about the dentist", "I couldn't find that call"),
        ("stop reminding me", "I haven't cancelled any."),
        ("cancel my daily reminder", "I haven't cancelled any."),  # the pills, or the call on weekdays
        ("stop calling me", "I haven't cancelled any."),
        ("cancel my reminder to call", "I haven't cancelled any."),
    ],
)
async def test_nothing_is_cancelled_when_it_is_not_clear_which(several, conn, said, answer):
    if said.endswith("to call"):
        repeats(conn, "Reminder: call dad.", -timedelta(hours=1), 0, "")
    assert answer in await several.cancel_reminders(m(said))
    assert not conn.execute("SELECT 1 FROM reminders WHERE cancelled IS NOT NULL").fetchall()


@pytest.mark.parametrize("when", ["tomorrow", "8", "friday", "noon", "midnight"])
async def test_a_time_after_for_cancels_nothing_that_only_mentions_it(settings, conn, when):
    sk = skills.Skills(settings, conn, None)
    repeats(conn, f"Reminder: get ready for {when}.", -timedelta(hours=1))
    assert "I haven't cancelled any" in await sk.cancel_reminders(m(f"cancel my reminder for {when}"))
    assert len(sk.pending()) == 1


async def test_the_same_words_on_two_days_are_told_apart(settings, conn):
    sk = skills.Skills(settings, conn, None)
    for day in ("0", "4"):
        repeats(conn, "Reminder: pay rent.", -timedelta(hours=1), 0, day)
    assert "every Friday" in await sk.cancel_reminders(m("cancel my reminder to pay rent every friday"))
    assert [r["repeat"] for r in sk.pending()] == ["0"]


@pytest.mark.parametrize(
    ("said", "left"),
    [
        ("cancel my reminder to take pills", 2),
        ("cancel my reminder to take pills at 9", 2),  # which 9?
        ("stop reminding me to take pills at 9", 2),
        ("cancel my reminder to take pills at 7 pm", 2),
        ("cancel my reminder to take pills at 9 p.m.", 1),
        ("cancel my reminder to take pills at 9 pm", 1),
        ("cancel my reminder to take pills every day at 9 pm", 1),
        ("cancel my reminders to take pills", 0),
        ("stop reminding me to take pills", 0),
    ],
)
async def test_the_same_words_at_two_times_are_cancelled_together_only_if_asked(settings, conn, said, left):
    sk = skills.Skills(settings, conn, None)
    for hour in (9, 21):
        day = datetime.now().astimezone() + timedelta(days=1)
        due = day.replace(hour=hour, minute=0, second=0, microsecond=0).astimezone(UTC)
        conn.execute(
            "INSERT INTO reminders(due, text, created, repeat) VALUES (?,?,?,?)",
            (due.isoformat(timespec="seconds"), "Reminder: take pills.", store.now(), DAILY),
        )
    out = await sk.cancel_reminders(m(said))
    kept = [r["due"] for r in sk.pending()]
    assert len(kept) == left and ("I haven't cancelled any" in out or "couldn't find" in out) == (left == 2)
    if left == 1:
        assert datetime.fromisoformat(kept[0]).astimezone().hour == 9


async def test_a_number_in_what_to_do_is_not_the_time(settings, conn):
    sk = skills.Skills(settings, conn, None)
    at = datetime.now().astimezone().replace(hour=20, minute=0, second=0, microsecond=0) - timedelta(days=1)
    repeats(conn, "Reminder: take 2 pills.", datetime.now().astimezone() - at)
    for hour in ("2 pm", "8 am", "8:30 pm"):
        assert "couldn't find" in await sk.cancel_reminders(
            m(f"cancel my reminder to take 2 pills at {hour}")
        )
    assert "couldn't find" in await sk.cancel_reminders(m("cancel my reminder about the day"))
    assert "Okay" in await sk.cancel_reminders(m("cancel my reminder to take 2 pills at 8 pm"))


async def test_a_wake_up_call_with_a_reason_is_offered_and_not_missed(settings, conn):
    sk = skills.Skills(settings, conn, None)
    repeats(conn, "Call: to run.", -timedelta(hours=1), 1)
    assert "a call to run every day at" in await sk.cancel_reminders(m("stop waking me up"))
    assert len(sk.pending()) == 1


@pytest.mark.parametrize(
    "said",
    [
        "stop calling me boss",
        "stop reminding me of my ex",
        "stop the call centre",
        "clear the call for papers",
    ],
)
def test_talk_about_calling_cancels_nothing(said):
    a = m(said)
    assert a is None or a.kind != "organise.reminders"


async def test_a_repeat_is_listed_as_one_and_an_undone_cancel_brings_back_its_next_time(several, conn):
    assert "take your pills every day at" in await several.list_reminders(None)
    await several.cancel_reminders(m("cancel my reminder to take pills"))
    n = conn.execute("SELECT id FROM reminders WHERE cancelled IS NOT NULL").fetchone()[0]
    conn.execute("UPDATE reminders SET due=? WHERE id=?", (store.now(-timedelta(days=2, hours=1)), n))
    back = skills.Action("organise.reminders", target="back", details={"ids": [n]}, summary="")
    assert await several.cancel_reminders(back) == "Okay, I've brought back 1."
    r = conn.execute("SELECT * FROM reminders WHERE id=?", (n,)).fetchone()
    assert r["cancelled"] is None and store.now() < r["due"] < store.now(timedelta(days=1))


@pytest.mark.parametrize("said", ["set a timer for 99999999999 hours", "remind me in 999999999 hours to x"])
def test_a_time_too_long_is_said_so(said):
    assert m(said).details["answer"] == skills.TOO_LONG


def test_minutes_before_something_is_not_a_clock_time():
    assert m("remind me 10 minutes before my meeting").details["answer"] == skills.NEEDS_CLOCK


async def test_a_stop_after_the_last_draft_saves_nothing(settings, conn, monkeypatch):
    class Box:
        def __init__(self, *_):
            pass

        def inbox(self, *_):
            return 1, False, [mail.Letter("1", "Sam", "s@example.com", "Hi", body="Free?")]

        def save_drafts(self, drafts):
            raise AssertionError("saved after a stop")

    async def write(*_):
        # the stop is already queued when the model answers, so it runs before the save does
        asyncio.get_running_loop().call_soon(stop)
        return "Yes."

    def stop():
        store.set_state(conn, "halt", "1")
        task.cancel()

    monkeypatch.setattr(skills, "Mail", Box)
    creds = {"gmail_address": "me@example.com", "gmail_app_password": SecretStr("x")}
    sk = skills.Skills(settings.model_copy(update=creds), conn, None, write)
    task = asyncio.create_task(sk.draft_replies(skills.Action("draft")))
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.get_state(conn, "mail.drafted", "[]") == "[]"


def test_a_long_row_of_numbers_does_not_hang_the_reminder_patterns():
    started = time.perf_counter()
    for text in ("remind me " + "11 " * 600 + "x", "remind me to go friday " + "11 " * 600 + "x"):
        assert not skills._NOT_NOW.match(text)
        m(text)
    assert time.perf_counter() - started < 1


async def test_stopping_drafts_mid_save_still_notes_them_and_saves_once(settings, conn, monkeypatch):
    saving, go, saved = threading.Event(), threading.Event(), []

    class Box:
        def __init__(self, *_):
            pass

        def inbox(self, limit, bodies, done):
            letters = (
                [] if "uid:1" in done else [mail.Letter("1", "Sam", "s@example.com", "Hi", body="Free?")]
            )
            return len(letters), False, letters

        def save_drafts(self, drafts):
            saved.extend(drafts)
            saving.set()
            go.wait(5)
            return [x.key for x, _ in drafts], [], False

    async def write(*_):
        return "Yes."

    monkeypatch.setattr(skills, "Mail", Box)
    creds = {"gmail_address": "me@example.com", "gmail_app_password": SecretStr("x")}
    sk = skills.Skills(settings.model_copy(update=creds), conn, None, write)
    first = asyncio.create_task(sk.draft_replies(skills.Action("draft")))
    await asyncio.to_thread(saving.wait, 5)
    first.cancel()
    await asyncio.sleep(0.01)
    first.cancel()  # "stop" said twice: the lock still waits for the save
    second = asyncio.create_task(sk.draft_replies(skills.Action("draft")))
    await asyncio.sleep(0.05)
    go.set()
    assert await second == "Nothing new from people to answer."
    assert first.cancelled() and len(saved) == 1


@pytest.mark.parametrize(
    ("said", "due", "task"),
    [
        ("remind me to call mum tomorrow evening at 7", datetime(2026, 11, 30, 19, 0), "call mum"),
        ("remind me to call mum at 7 tomorrow evening", datetime(2026, 11, 30, 19, 0), "call mum"),
        ("remind me tomorrow morning at 8 to run", datetime(2026, 11, 30, 8, 0), "run"),
        ("remind me tomorrow night to lock up at 9:30", datetime(2026, 11, 30, 21, 30), "lock up"),
        ("remind me tomorrow at 3 in the morning to look up", datetime(2026, 11, 30, 3, 0), "look up"),
        ("remind me tonight at 9 to lock up", datetime(2026, 11, 29, 21, 0), "lock up"),
        ("remind me to lock up tonight at 12", datetime(2026, 11, 30, 0, 0), "lock up"),
        ("remind me at midnight to lock up", datetime(2026, 11, 30, 0, 0), "lock up"),
        (
            "remind me at 5 to book a table for tonight",
            datetime(2026, 11, 29, 17, 0),
            "book a table for tonight",
        ),
        (
            "remind me at 5 to book a table for tonight at 8",
            datetime(2026, 11, 29, 17, 0),
            "book a table for tonight at 8",
        ),
        ("remind me at 9 in the morning tomorrow to eat", datetime(2026, 11, 30, 9, 0), "eat"),
        ("remind me at 9 to eat tomorrow", datetime(2026, 11, 30, 9, 0), "eat"),
        (
            "remind me at 9 to put the bins out tonight",
            datetime(2026, 11, 29, 21, 0),
            "put the bins out tonight",
        ),
        (
            "remind me at 5 to join the 6 o'clock call",
            datetime(2026, 11, 29, 17, 0),
            "join the 6 oclock call",
        ),
        ("remind me at 7 o'clock pm to eat", datetime(2026, 11, 29, 19, 0), "eat"),
        (
            "remind me at 8 am to call the bank tomorrow morning",
            datetime(2026, 11, 30, 8, 0),
            "call the bank",
        ),
        ("remind me this evening at 19:30 to run", datetime(2026, 11, 29, 19, 30), "run"),
        ("remind me to swing by at 6 pm", datetime(2026, 11, 29, 18, 0), "swing by"),
        ("remind me to drop by tonight at 8", datetime(2026, 11, 29, 20, 0), "drop by"),
        (
            "remind me to get ready for monday tonight at 8",
            datetime(2026, 11, 29, 20, 0),
            "get ready for monday",
        ),
        ("remind me at half past 5 to leave", datetime(2026, 11, 29, 17, 30), "leave"),
        ("remind me to run at 07:00", datetime(2026, 11, 30, 7, 0), "run"),
        ("remind me to call mum tomorrow 9 am", datetime(2026, 11, 30, 9, 0), "call mum"),
        ("Ahmad, can you remind me to call mum at 5 please?", datetime(2026, 11, 29, 17, 0), "call mum"),
        ("remind me at 12 noon tomorrow to eat", datetime(2026, 11, 30, 12, 0), "eat"),
        ("remind me at 7 o'clock tonight to eat", datetime(2026, 11, 29, 19, 0), "eat"),
        ("remind me at 5 today to eat", datetime(2026, 11, 29, 17, 0), "eat"),
        ("remind me tonight at 1 to eat", datetime(2026, 11, 30, 1, 0), "eat"),
        ("remind me tomorrow at 3 to pick up sam", datetime(2026, 11, 30, 15, 0), "pick up sam"),
        ("remind me tomorrow at 03:00 to look up", datetime(2026, 11, 30, 3, 0), "look up"),
    ],
)
def test_the_part_of_the_day_sets_the_time(said, due, task):
    a = m(said)
    assert a.details["due"].replace(tzinfo=None) == due and a.details["text"] == f"Reminder: {task}."


@pytest.mark.parametrize(
    "said",
    [
        "remind me to book a table for tonight at 8",
        "remind me to tell sam to come at 8 in the evening at 10",
        "remind me tonight to call the bank tomorrow at 10",
        "remind me at 5 to buy wine tonight",
        "remind me at 9 pm to run tomorrow morning",
        "remind me tomorrow at midnight to eat",
        "remind me at 9 to ask about the party tomorrow night",
        "remind me tonight at 5 to call mum",
        "remind me at 20 to 5 to leave",
        "remind me at 5 or 6 to leave",
        "remind me tomorrow morning at 19:00 to run",
        "remind me tonight at 14:00 to run",
        "remind me to go at 9 or 10 pm",
        "remind me to go after 9 pm",
        "remind me to go around 9 pm",
        "remind me at 9 am to buy snacks tomorrow night",
        "remind me to leave at quarter to 5 pm",
        "remind me to leave at 10 past 5 pm",
        "remind me 3 people are coming at 6",
        "remind me midnight mass starts at 11",
        "remind me to call mum at 5 and dad at 6",
        "remind me to finish the report by tomorrow at 5",
        "remind me at 5 to check the oven in 10 minutes",
        "remind me today at 5 on friday to pay rent",
        "remind me to pay rent on friday this evening at 7",
        "remind me about the meeting for friday at 3",
        "remind me on friday the 5th to pay rent",
        "remind me on friday or saturday to pay rent",
        "remind me to pay rent on friday or saturday at 9",
        "remind me on friday to call mum tomorrow",
        "remind me on friday to check the oven in 10 minutes",
        "remind me in 20 minutes on friday to eat",
        "remind me to eat on friday in 10 minutes",
        "remind me in 3 days and 2 hours to eat",
        "remind me on sunday at 7 to eat",  # today's name: tonight, or next week?
        "remind me tomorrow night at 12 to lock up",
        "remind me to eat 1.5 hours from now",
        "remind me in 1 hour 30 to eat",
        "remind me to eat twenty five minutes from now",
        "remind me to eat sixty five minutes from now",
        "remind me to eat one hundred twenty minutes from now",
        "remind me to eat a hundred and twenty minutes from now",
        "remind me to eat 1 day and 3 hours from now",
        "remind me to leave 1 day 3 hours from now",
        "remind me to leave two weeks 3 hours from now",
        "remind me to leave twenty one days 3 hours from now",
        "remind me to leave forty five days 3 hours from now",
        "remind me to leave in one hundred 20 minutes from now",
        "remind me to leave 2 weeks 3 days from now",
        "remind me to leave 2 months 3 days from now",
        "remind me to eat twenty two days from now",
        "remind me to eat 1.5 days from now",
        "remind me to eat a quarter of an hour from now",
        "remind me to sleep for 8 hours 10 minutes from now",
        "remind me in 1 day 3 hours to turn left at the point",
        "remind me in two weeks three hours to eat",
        "remind me 1 week 3 days from now to eat",
        "call me in 1 day 3 hours about the rent",
        "can you remind me to eat in 1½ hours please",
        "set a timer for 1½ hours",
        "set a 1½-hour timer",
        "remind me in half an hour and 10 minutes to eat",
        "remind me in 1 hour 30 call mum",
        "remind me in 1 hour and 30 to call mum",
        "remind me to pay on jan 5th 2027 at 6 pm",
        "remind me to pay 5 jan 2027 at 6 pm",
        "remind me to pay fri at 6 pm",
        "remind me to pay on fri evening at 6",
        "remind me at 6 pm fri to pay",
        "remind me to book a table for fri at 8 pm",
        "remind me to submit the form by jan 5 at 6 pm",
        "remind me to pay on the 1st of jan at 5 pm",
        "remind me to pay on weds at 3 pm",
        "remind me to feed the cat sat morning at 9",
        "remind me 1.5 hours from now to eat",
        "remind me one point five hours from now to eat",
        "remind me 5/1 at 3 pm to call mum",
        "remind me at 6 pm to call mum on 5/1",
        "remind me 2.5 hours from now to call mum",
        "remind me to eat one hour and 10.5 minutes from now",
        "remind me to call mum 5/1 at 3 pm",
        "remind me in 1½ hours to call mum",
        "remind me in 1/2 hour to call mum",
        "remind me in an hour and a quarter to call mum",
        "remind me in 1 hour and 5 call mum",
        "remind me to eat seventy five minutes from now",
        "remind me to eat ninety five minutes from now",
        "remind me to eat one point five hours from now",
        "call me 1.5 hours from now",
    ],
)
def test_a_time_that_can_be_read_two_ways_is_not_guessed(said):
    assert m(said).details["answer"] == skills.WHICH_TIME


def _said_in_every_order(*words):
    for order in itertools.permutations(words):
        for i in range(len(order) + 1):
            yield " ".join(["remind me", *order[:i], "to eat", *order[i:]])


@pytest.mark.parametrize(
    "later", ["every day", "daily", "every night", "on friday", "next week", "in 3 days"]
)
def test_a_repeat_or_another_day_never_sets_a_reminder_wherever_it_is_said(later):
    for day, clock in itertools.product(
        ("tonight", "this evening", "today", "tomorrow morning"), ("at 8", "at noon")
    ):
        for said in _said_in_every_order(later, day, clock):
            a = m(said)
            assert a is None or a.kind != "self.reminder", said


@pytest.mark.parametrize(
    ("day", "clock", "due"),
    [
        ("tonight", "at 8 pm", datetime(2026, 11, 29, 20, 0)),
        ("this evening", "at 7 pm", datetime(2026, 11, 29, 19, 0)),
        ("today", "at 5 pm", datetime(2026, 11, 29, 17, 0)),
        ("tomorrow", "at 9 am", datetime(2026, 11, 30, 9, 0)),
        ("tomorrow morning", "at 8 am", datetime(2026, 11, 30, 8, 0)),
    ],
)
def test_a_clear_time_is_set_in_whatever_order_it_is_said(day, clock, due):
    for said in _said_in_every_order(day, clock):
        a = m(said)
        assert a.kind == "self.reminder" and a.details["due"].replace(tzinfo=None) == due, said


def test_a_bare_hour_just_before_midnight_is_the_next_one_to_come():
    late = datetime(2026, 11, 29, 23, 50).astimezone()
    due = skills.match("remind me to call mum at 7", base=late).details["due"]
    assert due.replace(tzinfo=None) == datetime(2026, 11, 30, 7, 0)


def test_a_question_that_ends_in_a_time_sets_nothing():
    assert m("remind me what i said at 5") is None


def test_a_time_already_past_today_is_said_so():
    assert m("remind me this morning at 11 to eat").details["answer"] == skills.PASSED


@pytest.mark.parametrize(
    "said",
    [
        "what's the weather in Tokyo",
        "what's the weather in Tokyo tomorrow",
        "how hot is it in the oven",
        "will it rain the day after tomorrow",
        "will it rain tomorrow and the day after tomorrow",
        "will it rain tomorrow or on friday",
        "what's friday's weather",
        "what's the weather for the next 3 days",
    ],
)
async def test_weather_for_another_day_or_place_is_not_answered_with_todays(settings, conn, said):
    sk = skills.Skills(settings.model_copy(update={"ahmad_place": "Penang"}), conn, None)
    assert await sk.weather(m(said)) == "I only have today's and tomorrow's weather in Penang."


@pytest.mark.parametrize(
    ("said", "answer"),
    [
        (
            "what's the weather",
            "It's 27 degrees and mostly clear in Singapore. "
            "Today's high is 31, with a 40 percent chance of rain.",
        ),
        *(
            (said, "Tomorrow's high in Singapore is 28, with a 92 percent chance of rain.")
            for said in (
                "will it rain tomorrow",
                "will it rain tmr",
                "what's tomorrow's weather",
                "what's the weather in Singapore tomorrow",
            )
        ),
    ],
)
async def test_the_weather_is_that_of_the_day_asked_about(settings, conn, monkeypatch, said, answer):
    def forecast(request):
        assert request.url.params["forecast_days"] == "2"
        days = {"temperature_2m_max": [31.2, 28.4], "precipitation_probability_max": [40, 92]}
        return httpx.Response(
            200, json={"current": {"temperature_2m": 27.1, "weather_code": 1}, "daily": days}
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client(transport=httpx.MockTransport(forecast)))
    assert await skills.Skills(settings, conn, None).weather(m(said)) == answer


def test_a_weather_question_about_here_and_today_names_no_other_place():
    for said in (
        "what's the weather",
        "how hot is it in the evening",
        "weather in celsius",
        "will it rain in the next hour",
    ):
        assert m(said).details == {"place": "", "day": ""}


@pytest.mark.parametrize(
    "said",
    [
        "search my email for the bank statement",
        "search for the wifi password in my notes",
        "search my downloads for the payslip",
        "search my laptop for the tax letter",
        "search for my passport scan on my laptop",
        "look up the tax letter on my laptop",
        "search for the oncology report on my laptop",
        "search for the oncology report on my laptop please",
        "search online banking statement in my downloads",
        "search best holiday pictures in my photos",
        "search my google drive for tax returns",
        "search for the bank in my work email",
        "search for do not resuscitate documents on my laptop",
        "search for how to divorce letter on my laptop",
        "look up tips for the wedding speech in my downloads",
        "search for the invoice from ali on my desktop",
        "google my calendar for friday",
        "search my photos",
        "search for the beach trip in my photos",
    ],
)
def test_the_owners_own_things_are_not_searched_on_the_web(said):
    assert m(said).details["answer"] == skills.CANT_SEARCH


@pytest.mark.parametrize(
    "said",
    [
        "google my laptop won't turn on",
        "google how to print on my laptop",
        "search how to fix a slow laptop",
        "search the web for how to print on my laptop",
        "search online for how to sort files on my laptop",
        "look up the best way to clean a laptop screen",
    ],
)
def test_a_question_about_the_laptop_is_still_searched_on_the_web(said):
    assert m(said).kind == "read.web"


def test_a_question_about_email_does_not_open_the_inbox():
    assert m("check how to set up gmail") is None


async def test_a_reminder_for_another_day_says_the_day(settings, conn):
    sk = skills.Skills(settings, conn, None)
    noon = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    for days in (1, 3):
        conn.execute(
            "INSERT INTO reminders(due, text, created) VALUES (?, 'Reminder: pay rent.', ?)",
            ((noon + timedelta(days=days)).astimezone(UTC).isoformat(), store.now()),
        )
    said = await sk.list_reminders(skills.Action("read.reminders"))
    assert "pay rent tomorrow at noon" in said and f"pay rent on {noon + timedelta(days=3):%A}" in said


async def test_a_cancelled_reminder_whose_time_has_passed_stays_cancelled(settings, conn):
    gate = Gate(conn, settings.ahmad_home / "autonomy.yaml")
    sk = skills.Skills(settings, conn, None)
    sk.register(gate)
    await gate.run(skills.match("remind me in 1 hour to eat"))
    await gate.run(skills.match("cancel my reminder"))
    conn.execute("UPDATE reminders SET due=?", (store.now(-timedelta(minutes=1)),))
    assert "time has passed" in (await gate.undo()).text


async def test_a_stop_that_cancels_nothing_still_saves_no_drafts(settings, conn, monkeypatch):
    class Box:
        def __init__(self, *_):
            pass

        def inbox(self, *_):
            return 1, False, [mail.Letter("1", "Sam", "s@example.com", "Hi", body="Free?")]

        def save_drafts(self, drafts):
            raise AssertionError("saved after a stop")

    async def write(*_):
        store.set_state(conn, "halt", "1")
        return "Yes."

    monkeypatch.setattr(skills, "Mail", Box)
    creds = {"gmail_address": "me@example.com", "gmail_app_password": SecretStr("x")}
    sk = skills.Skills(settings.model_copy(update=creds), conn, None, write)
    with pytest.raises(asyncio.CancelledError):
        await sk.draft_replies(skills.Action("draft"))


@pytest.mark.parametrize(
    ("said", "due", "when"),
    [  # BASE is Sunday 29 November 2026, 3 pm
        ("on friday", datetime(2026, 12, 4, 9), "on Friday, 4 December at 9 a.m., as you gave no time"),
        ("next monday at 9", datetime(2026, 11, 30, 9), "on Monday, 30 November at 9 a.m."),
        ("at 5 on friday", datetime(2026, 12, 4, 17), "on Friday, 4 December at 5 p.m."),
        ("saturday night at 9 pm", datetime(2026, 12, 5, 21), "on Saturday, 5 December at 9 p.m."),
        ("at 8 in the evening on friday", datetime(2026, 12, 4, 20), "on Friday, 4 December at 8 p.m."),
        ("on sunday at 8 pm", datetime(2026, 11, 29, 20), "on Sunday, 29 November at 8 p.m."),
        ("on sunday", datetime(2026, 12, 6, 9), "on Sunday, 6 December at 9 a.m., as you gave no time"),
        ("on 3 january at noon", datetime(2027, 1, 3, 12), "on Sunday, 3 January at noon"),
        ("on january 3rd 2027 at 9", datetime(2027, 1, 3, 9), "on Sunday, 3 January at 9 a.m."),
        ("on 1 november at 9", datetime(2027, 11, 1, 9), "on Monday, 1 November at 9 a.m."),
        ("on the 31st at 9", datetime(2026, 12, 31, 9), "on Thursday, 31 December at 9 a.m."),
        ("the day after tomorrow at 9", datetime(2026, 12, 1, 9), "on Tuesday, 1 December at 9 a.m."),
        ("in 3 days at 9", datetime(2026, 12, 2, 9), "on Wednesday, 2 December at 9 a.m."),
        ("in two weeks at 9", datetime(2026, 12, 13, 9), "on Sunday, 13 December at 9 a.m."),
        ("2 days from now at 9", datetime(2026, 12, 1, 9), "on Tuesday, 1 December at 9 a.m."),
        ("tomorrow", datetime(2026, 11, 30, 9), "on Monday, 30 November at 9 a.m., as you gave no time"),
    ],
)
def test_a_day_or_a_date_is_set_and_read_back(said, due, when):
    for words in (f"remind me {said} to pay rent", f"remind me to pay rent {said}"):
        a = m(words)
        assert a.details["due"].replace(tzinfo=None) == due, words
        assert a.details["confirm"].rstrip(".") == f"Okay, I'll remind you to pay rent {when}".rstrip(".")


@pytest.mark.parametrize(
    ("said", "answer"),
    [
        ("on 30 february", skills.NO_DATE),
        ("on the 32nd", skills.NO_DATE),
        ("on 3 january 2030", skills.TOO_FAR),
        ("in 999999999999 days", skills.TOO_FAR),
        ("on 29 november", skills.PASSED),
        ("on 3 january 2020", skills.GONE),
        ("friday evening", skills.NEEDS_CLOCK),
    ],
)
def test_a_date_that_cannot_be_set_is_said_so(said, answer):
    assert m(f"remind me {said} to pay rent").details["answer"] == answer


def test_next_friday_is_asked_about_when_it_could_be_either_of_two():
    monday = datetime(2026, 11, 30, 15, 0).astimezone()
    a = skills.match("remind me next friday to pay rent", monday)
    assert a.details["answer"] == (
        "Next Friday could be 4 December or 11 December, so I haven't set anything."
    )


@pytest.mark.parametrize(
    ("said", "due", "confirm"),
    [
        ("call me at 7", datetime(2026, 11, 29, 19), "Okay, I'll call you at 7 p.m."),
        (
            "call me at 7 to wake me up",
            datetime(2026, 11, 29, 19),
            "Okay, I'll call you at 7 p.m. to wake you up.",
        ),
        (
            "call me tomorrow at 3 about the dentist",
            datetime(2026, 11, 30, 15),
            "Okay, I'll call you tomorrow at 3 p.m. about the dentist.",
        ),
        ("call me in 20 minutes", datetime(2026, 11, 29, 15, 20), "Okay, I'll call you in 20 minutes."),
        (
            "wake me up at 6 30",
            datetime(2026, 11, 30, 6, 30),
            "Okay, I'll call you tomorrow at 6:30 a.m. to wake you up.",
        ),
        (
            "can you ring me on friday at 9 please",
            datetime(2026, 12, 4, 9),
            "Okay, I'll call you on Friday, 4 December at 9 a.m.",
        ),
        (
            "call me friday",
            datetime(2026, 12, 4, 9),
            "Okay, I'll call you on Friday, 4 December at 9 a.m., as you gave no time.",
        ),
    ],
)
def test_a_call_at_a_set_time(said, due, confirm):
    a = m(said)
    assert (a.kind, a.details["call"], a.details["confirm"]) == ("self.reminder", True, confirm)
    assert a.details["due"].replace(tzinfo=None) == due


@pytest.mark.parametrize(
    "said",
    [
        "call me a taxi",
        "call me a taxi at 7",
        "call me a taxi next week",
        "call me at 7 a liar",
        "wake me up",
    ],
)
def test_words_that_ask_for_no_call(said):
    assert m(said) is None


async def test_a_call_is_listed_as_one_and_refused_when_calls_are_not_set_up(settings, conn, monkeypatch):
    sk = skills.Skills(settings, conn, None)
    asked = skills.match("call me in 20 minutes about the dentist")
    monkeypatch.setattr(callctl, "can_answer", lambda _s: False)
    with pytest.raises(Failed, match="I haven't set anything"):
        await sk.add_reminder(asked)
    assert not sk.pending()
    monkeypatch.setattr(callctl, "can_answer", lambda _s: True)
    await sk.add_reminder(asked)
    assert "a call about the dentist " in await sk.list_reminders(skills.Action("read.reminders"))
    assert await sk.cancel_reminders(skills.Action("organise.reminders", target="reminder")) == (
        "Okay, cancelled 1."
    )


@pytest.mark.parametrize(
    ("heard", "meant"),
    [
        ("remind me in tutty minutes to eat", "remind me in thirty minutes to eat"),
        ("remind me to pay rent in tree days at 5 pm", "remind me to pay rent in three days at 5 pm"),
        ("remind me on choose day at 6 pm to eat", "remind me on tuesday at 6 pm to eat"),
        ("remind me to eat on tursday at 6 pm", "remind me to eat on thursday at 6 pm"),
    ],
)
def test_his_accent_as_it_gets_heard_sets_the_time_he_meant(heard, meant):
    base = datetime(2026, 12, 26, 15).astimezone()
    assert skills.match(heard, base).details == skills.match(meant, base).details
    assert (
        skills.match("remind me at 6 pm to water the tree", base).details["text"]
        == "Reminder: water the tree."
    )


@pytest.mark.parametrize(
    "said",
    [
        "to pay a week on tuesday",
        "tuesday after next to pay",
        "on friday the fifth to pay",
        "to pay at quarter past 5 on friday",
        "on friday at quarter past 5 to pay",
        "to pay around 5 on friday",
        "to pay just before 5 on friday",
        "on friday at six to pay",
        "to pay at six on friday",
        "on friday at half past six to pay",
        "to submit the form by friday",
        "to pay rent on Jan 5 at 9 am",
        "to pay rent on 5th Jan at 9 am",
        "to pay rent on 5/1 at 9 am",
        "to pay rent on 2027-01-05 at 9 am",
        "to pay rent on fri at 9 am",
        "to pay rent every fri at 9 am",
        "to pay rent tmr at 9 am",
        "at 9 am on fri to pay rent",
        "at 9 am to pay rent on fri",
    ],
)
def test_a_day_with_words_it_cannot_place_sets_nothing(said):
    assert m(f"remind me {said}").details["answer"] == skills.WHICH_TIME


@pytest.mark.parametrize(
    "said",
    [
        "at 9 am to book a flight for jan 5",
        "to sit in the sun at 9 am",
        "to buy the fri paper at 9 am",
        "in 1 hour to buy 30 eggs",
        "in 10 minutes 20 pushups",
        "in 20 minutes one to one with sam",
        "in 20 minutes a to do list review",
        "at 9 am to add 1/2 cup of sugar",
        "in 10 minutes to take a 1/2 hour break",
        "in 10 minutes to sign the form by 5/1",
        "at 9 am to take a 1/2 hour break",
        "at 9 am to book a flight for 5/1",
        "at 6 pm to split the bill 50/50",
        "to split the bill 50/50 at 6 pm",
        "tomorrow at 9 am to pay invoice 5/10",
        "at 6 pm to check the server runs 24/7",
        "at 6 pm to work on 1/2 of the essay",
        "to read chapter 3 10 minutes from now",
        "to call 911 10 minutes from now",
        "to check the meeting point 10 minutes from now",
        "to buy food for 3 days 10 minutes from now",
        "to pay 1 50 at 9 am",
        "to read chapter 3 in 5 minutes",
        "to send 3 files 10 minutes from now",
        "to read chapter 3 ten minutes from now",
        "in 20 minutes to stretch",
    ],
)
def test_words_that_only_look_like_a_short_date_or_a_time_stay_in_the_task(said):
    assert m(f"remind me {said}").kind == "self.reminder"


async def test_a_planned_call_is_cancelled_by_name_and_the_reminders_stay(settings, conn, monkeypatch):
    sk = skills.Skills(settings, conn, None)
    add = "INSERT INTO reminders(due, text, created, call) VALUES ('2099-01-01T00:00:00+00:00', ?, '2026', ?)"
    conn.execute(add, ("Reminder: eat.", 0))
    conn.execute(add, ("Call: to wake you up.", 1))
    for said in ("cancel my call", "cancel the call", "cancel my wake up call", "cancel all my calls"):
        assert m(said).target.removesuffix("s") == "call"
    assert m("what calls do i have").kind == "read.reminders"
    assert await sk.cancel_reminders(m("cancel my call")) == "Okay, cancelled 1."
    assert [r["text"] for r in sk.pending()] == ["Reminder: eat."]


def test_call_me_again_plans_a_call():
    assert m("call me again in 10 minutes").details == m("call me in 10 minutes").details


@pytest.mark.parametrize("said", ["call me tonight", "call me this evening", "ring me in the morning"])
def test_a_call_with_no_clock_time_is_refused_aloud(said):
    assert m(said).details["answer"] == skills.NEEDS_CLOCK


def test_a_day_on_the_other_side_of_summer_time_keeps_the_clock_time():
    code = (
        "from datetime import datetime; from ahmad import skills;"
        "b = datetime(2026, 12, 26, 15).astimezone();"
        "d = skills.match('remind me on 15 july at 9 am to eat', b).details['due'];"
        "print(b.utcoffset() != d.utcoffset(), d.hour, d.astimezone().hour);"
        "night = datetime(2027, 3, 14, 1).astimezone();"  # a Sunday, an hour before the clocks change
        "said = ('on 14 march at 2:30 am', 'on sunday at 2:30 am');"
        "print([skills.match(f'remind me {x} to eat', night).details.get('answer') == skills.SKIPPED"
        " for x in said]);"
        "print(skills.match('remind me next sunday at 2:30 am to eat', night).details['due'].day)"
    )
    env = {**os.environ, "TZ": "EST5EDT"}
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
    )
    assert out.stdout.splitlines() == ["True 9 9", "[True, True]", "21"]


def test_a_day_with_no_task_is_said_and_half_past_wakes_him():
    assert m("remind me at 6 on friday").details["answer"] == skills.NO_TASK
    due = m("wake me up at half past 6").details["due"]
    assert (due.hour, due.minute) == (6, 30)
    assert m("remind me on friday to buy 5 apples").details["text"] == "Reminder: buy 5 apples."


def test_a_misheard_day_name_is_that_day_and_never_today():
    for said in (
        "remind me to pay rent on fry day at 6 pm",
        "remind me to pay rent wensday at 6 pm",
        "remind me at 6 pm to pay rent on tues day",
        "remind me thurs day at 6 pm to pay rent",
        "call me on satur day at 6 pm",
    ):
        a = m(said)
        assert a.details["due"].date() > BASE.date() and a.details["due"].hour == 18, said
    for said in ("to pay rent fry day 6 pm", "to pay rent fry day at noon", "at 6 pm fry day to pay rent"):
        assert m(f"remind me {said}").details["answer"] == skills.WHICH_TIME, said
    assert m("remind me at 5 to buy fry day snacks").details["text"] == "Reminder: buy fry day snacks."
