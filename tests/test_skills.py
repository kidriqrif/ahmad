from datetime import datetime, timedelta

import pytest

from ahmad import skills
from ahmad.core import store
from ahmad.intents import normalise
from ahmad.policy import Gate
from ahmad.server import Server

BASE = datetime(2026, 11, 29, 15, 0).astimezone()  # 3 pm


def m(said):
    return skills.match(normalise(said), BASE)


@pytest.mark.parametrize(
    ("said", "kind"),
    [
        ("what time is it", "read.time"),
        ("What's the time?", "read.time"),
        ("what's the date today", "read.time"),
        ("what's the weather like", "read.weather"),
        ("is it going to rain", "read.weather"),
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

    srv = Server(settings, conn, assistant=object(), owner_sid="S-1-0-0")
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
