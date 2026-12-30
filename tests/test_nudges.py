"""What Ahmad says unasked: a low battery, a full drive, the morning brief and the evening check-in."""

from datetime import datetime, timedelta

import pytest
from test_server import ME, Frontend, _talk, _until_done

from ahmad import laptop, nudges, skills
from ahmad.assistant import Assistant
from ahmad.core.store import get_state, set_state
from ahmad.policy import Action
from ahmad.server import Server

GB = 2**30
DAY = datetime(2026, 12, 19, 10, 0).astimezone()


def at(hour, day=19):
    return DAY.replace(hour=hour, day=day)


def said(conn, percent, plugged=False, free=100 * GB, t=DAY):
    return nudges.warnings(conn, (percent, plugged), free, t)


# ---- battery ------------------------------------------------------------------------------------------


def test_the_battery_is_mentioned_at_twenty_and_again_at_ten_and_no_more(conn):
    assert said(conn, 60) == [] and said(conn, 21) == []
    assert "20 percent" in said(conn, 20)[0]
    assert said(conn, 19) == [] and said(conn, 15) == []  # once per level, not once per minute
    assert "10 percent" in said(conn, 10)[0]
    assert said(conn, 9) == [] and said(conn, 3) == []


def test_a_battery_that_starts_below_a_level_says_the_lowest_one_once(conn):
    assert "8 percent" in said(conn, 8)[0]
    assert said(conn, 7) == []


def test_plugging_in_starts_it_over(conn):
    said(conn, 10)
    assert said(conn, 12, plugged=True) == []
    assert "18 percent" in said(conn, 18)[0]  # a new time on battery: the 20 level speaks again


def test_a_charging_battery_is_never_mentioned(conn):
    assert said(conn, 5, plugged=True) == []


def test_a_laptop_without_a_battery_has_nothing_to_say(conn):
    assert nudges.warnings(conn, None, 100 * GB, DAY) == []


# ---- the drive ----------------------------------------------------------------------------------------


def test_a_nearly_full_drive_is_mentioned_once_a_day(conn):
    out = said(conn, 90, free=4 * GB)
    assert len(out) == 1 and "4 gigabytes" in out[0]
    assert said(conn, 90, free=4 * GB, t=at(15)) == []
    assert len(said(conn, 90, free=4 * GB, t=at(10, day=20))) == 1


def test_plenty_of_room_is_not_mentioned(conn):
    assert said(conn, 90, free=nudges.LOW_DISK) == []


# ---- quiet hours and the switch -----------------------------------------------------------------------


@pytest.mark.parametrize("hour", [0, 3, 7, 22, 23])
def test_at_night_the_battery_still_speaks_but_the_drive_waits_for_morning(conn, hour):
    out = said(conn, 5, free=GB, t=at(hour))
    assert len(out) == 1 and "battery" in out[0]
    assert "drive" in said(conn, 5, free=GB, t=at(9))[0]  # nothing was used up: the morning still gets it


def test_the_warnings_switch_silences_them(conn):
    set_state(conn, "warnings.off", "1")
    assert said(conn, 5, free=GB) == []


def test_charging_still_starts_the_battery_over_while_the_warnings_are_off(conn):
    assert "10 percent" in said(conn, 10)[0]
    set_state(conn, "warnings.off", "1")
    assert said(conn, 50, plugged=True) == []
    assert get_state(conn, "nudge.battery") == "101"
    set_state(conn, "warnings.off", "0")
    assert "10 percent" in said(conn, 10)[0]  # not stuck at the old level


# ---- the morning brief --------------------------------------------------------------------------------


@pytest.mark.parametrize("hour, due", [(7, False), (8, True), (11, True), (12, False), (20, False)])
def test_the_brief_is_due_only_in_the_morning(conn, hour, due):
    assert nudges.brief_due(conn, at(hour), at(hour)) is due


def test_the_brief_waits_for_the_owner_to_ask_something(conn):
    assert not nudges.brief_due(conn, at(9), None)  # nobody has been at the laptop since core started
    assert not nudges.brief_due(conn, at(9), at(8))  # last heard from an hour ago
    assert nudges.brief_due(conn, at(9), DAY.replace(hour=8, minute=50))


def test_a_question_from_before_the_window_does_not_count(conn):
    soon = at(8).replace(minute=5)
    assert not nudges.brief_due(conn, soon, at(7).replace(minute=59))  # recent, but before the window
    assert nudges.brief_due(conn, soon, at(8))
    late = at(18).replace(minute=5)
    assert not nudges.checkin_due(conn, late, at(17).replace(minute=59))
    assert nudges.checkin_due(conn, late, at(18))


def test_a_brief_that_failed_is_not_tried_again_for_a_quarter_of_an_hour(conn):
    set_state(conn, "brief.tried", at(9).isoformat())
    for minutes, due in [(1, False), (14, False), (15, True)]:
        t = at(9) + timedelta(minutes=minutes)
        assert nudges.brief_due(conn, t, t) is due
    assert nudges.checkin_due(conn, at(19), at(19))  # the other one has its own note


def test_the_brief_is_due_once_a_day(conn):
    assert nudges.brief_due(conn, at(9), at(9))
    set_state(conn, "brief.last", at(9).date().isoformat())
    assert not nudges.brief_due(conn, at(10), at(10))
    assert nudges.brief_due(conn, at(9, day=20), at(9, day=20))


def test_the_brief_can_be_switched_off(conn):
    set_state(conn, "brief.off", "1")
    assert not nudges.brief_due(conn, at(9), at(9))


@pytest.mark.parametrize("hour, due", [(9, False), (17, False), (18, True), (21, True), (22, False)])
def test_the_check_in_is_due_only_in_the_evening(conn, hour, due):
    assert nudges.checkin_due(conn, at(hour), at(hour)) is due


def test_the_check_in_and_the_brief_are_each_once_a_day_and_separate(conn):
    set_state(conn, "brief.last", at(9).date().isoformat())
    assert nudges.checkin_due(conn, at(19), at(19))  # the morning's brief doesn't use up the evening
    set_state(conn, "checkin.last", at(19).date().isoformat())
    assert not nudges.checkin_due(conn, at(20), at(20))
    assert nudges.checkin_due(conn, at(19, day=20), at(19, day=20))


def test_the_check_in_waits_for_the_owner_and_can_be_switched_off(conn):
    assert not nudges.checkin_due(conn, at(19), None) and not nudges.checkin_due(conn, at(19), at(17))
    set_state(conn, "checkin.off", "1")
    assert not nudges.checkin_due(conn, at(19), at(19))
    assert nudges.brief_due(conn, at(9), at(9))  # the other one is not affected


# ---- what the brief says ------------------------------------------------------------------------------


@pytest.fixture
def sk(settings, conn, monkeypatch):
    async def no_weather(self, a):
        return skills.NO_WEATHER

    monkeypatch.setattr(skills.Skills, "weather", no_weather)
    return skills.Skills(settings, conn, None)


async def test_the_brief_leaves_out_the_weather_it_could_not_get(sk):
    out = await sk.read_brief(Action("read.brief"))
    assert out.startswith("Good ") and "weather" not in out


async def test_the_brief_includes_the_weather_when_there_is_some(sk, monkeypatch):
    async def sunny(self, a):
        return "It's 30 degrees and sunny."

    monkeypatch.setattr(skills.Skills, "weather", sunny)
    assert "It's 30 degrees and sunny." in await sk.read_brief(Action("read.brief"))


async def test_the_brief_counts_reminders_and_open_to_dos(sk, conn):
    await sk.add_note(Action("self.note", target="todo", details={"text": "buy milk"}))
    await sk.add_note(Action("self.note", target="todo", details={"text": "call mum"}))
    conn.execute(
        "INSERT INTO reminders(due, text, created) VALUES (?, 'Reminder: x.', 'now')",
        ("2030-01-01T09:00:00+00:00",),
    )
    out = await sk.read_brief(Action("read.brief"))
    assert "one reminder coming up" in out and "2 open on your to-do list" in out


@pytest.mark.parametrize(
    "text", ["brief me", "my morning brief", "give me my briefing", "catch me up", "good morning"]
)
def test_the_brief_can_be_asked_for(text):
    from ahmad.intents import normalise

    assert skills.match(normalise(text)).kind == "read.brief"


async def test_the_check_in_has_no_weather_and_offers_a_reminder_for_tomorrow(sk, monkeypatch):
    async def sunny(self, a):
        return "It's 30 degrees and sunny."

    monkeypatch.setattr(skills.Skills, "weather", sunny)
    await sk.add_note(Action("self.note", target="todo", details={"text": "buy milk"}))
    out = await sk.read_brief(Action("read.brief", target="evening"))
    assert "Quick check-in." in out and "sunny" not in out
    assert "1 open on your to-do list" in out and out.endswith("reminder set for tomorrow.")


@pytest.mark.parametrize("text", ["good evening", "evening check in", "give me my evening check-in"])
def test_the_check_in_can_be_asked_for(text):
    from ahmad.intents import normalise

    a = skills.match(normalise(text))
    assert (a.kind, a.target) == ("read.brief", "evening")


@pytest.mark.parametrize(
    "text, target, on",
    [
        ("turn off the evening check in", "checkin", False),
        ("switch on my evening check-ins", "checkin", True),
        ("turn off the morning brief", "brief", False),
        ("switch on my morning briefing", "brief", True),
        ("turn off the warnings", "warnings", False),
        ("turn on battery warnings", "warnings", True),
        ("turn off the night dimming", "dim", False),
        ("turn on automatic screen dimming", "dim", True),
    ],
)
def test_the_brief_and_the_warnings_have_switches(text, target, on):
    from ahmad.intents import normalise

    a = skills.match(normalise(text))
    assert (a.kind, a.target, a.details["on"]) == ("organise.brief", target, on)


async def test_the_switches_are_kept(sk, conn):
    assert "off" in await sk.switch(Action("organise.brief", target="brief", details={"on": False}))
    assert get_state(conn, "brief.off") == "1"
    await sk.switch(Action("organise.brief", target="brief", details={"on": True}))
    assert get_state(conn, "brief.off") == "0"
    await sk.switch(Action("organise.brief", target="warnings", details={"on": False}))
    assert get_state(conn, "warnings.off") == "1"
    assert "evening check-in is off" in await sk.switch(
        Action("organise.brief", target="checkin", details={"on": False})
    )
    assert get_state(conn, "checkin.off") == "1" and get_state(conn, "brief.off") == "0"


# ---- the server's minute tick -------------------------------------------------------------------------


@pytest.fixture
def srv(settings, conn, brains, monkeypatch):
    s = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)

    async def brief(a):
        return "Good morning. Here is your brief."

    s.a.skills.read_brief = brief
    s.owner_seen = at(9)  # the owner asked something a moment ago
    monkeypatch.setattr(laptop, "charge", lambda: (15, False))
    monkeypatch.setattr(laptop, "free_space", lambda: 100 * GB)
    return s


def held(conn):
    return [r["text"] for r in conn.execute("SELECT text FROM reminders WHERE delivered IS NULL ORDER BY id")]


async def test_the_tick_holds_the_brief_and_a_warning_for_the_laptop(srv, conn):
    srv.clients.add(Frontend(lambda: None))
    assert await srv.nudge(at(9)) == 2
    assert "15 percent" in held(conn)[0] and held(conn)[1] == "Good morning. Here is your brief."
    assert await srv.nudge(at(9)) == 0  # neither is said twice


async def test_the_tick_waits_for_a_window_and_says_nothing_into_the_void(srv, conn):
    assert await srv.nudge(at(9)) == 0 and held(conn) == []
    assert get_state(conn, "brief.last") == ""  # nothing used up: it is said when one connects
    srv.clients.add(Frontend(lambda: None))
    assert await srv.nudge(at(9)) == 2


async def test_the_tick_says_nothing_while_halted(srv, conn):
    srv.clients.add(Frontend(lambda: None))
    set_state(conn, "halt", "1")
    assert await srv.nudge(at(9)) == 0 and held(conn) == []
    set_state(conn, "halt", "0")
    assert await srv.nudge(at(9)) == 2


async def test_a_switched_off_brief_is_not_said(srv, conn):
    srv.clients.add(Frontend(lambda: None))
    set_state(conn, "brief.off", "1")
    assert await srv.nudge(at(9)) == 1  # the battery still is


async def test_the_tick_holds_the_evening_check_in_and_not_the_brief(srv, conn):
    async def read(a):
        return f"read {a.target or 'morning'}"

    srv.a.skills.read_brief = read
    srv.owner_seen = at(19)
    srv.clients.add(Frontend(lambda: None))
    assert await srv.nudge(at(19)) == 2  # the check-in, and the battery
    assert held(conn)[1] == "read evening"
    assert (
        get_state(conn, "checkin.last") == at(19).date().isoformat() and get_state(conn, "brief.last") == ""
    )
    assert await srv.nudge(at(19)) == 0


async def test_the_brief_waits_until_the_owner_has_asked_something(srv, conn):
    srv.clients.add(Frontend(lambda: None))
    srv.owner_seen = None
    assert await srv.nudge(at(9)) == 1  # the battery warning doesn't wait for anyone
    assert get_state(conn, "brief.last") == ""
    srv.owner_seen = at(9)
    assert await srv.nudge(at(9)) == 1  # now the brief


async def test_a_turn_from_the_owner_counts_and_one_from_noise_does_not(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        r, w = await _talk(
            settings.ahmad_pipe, {"type": "hear", "id": 1, "text": "how are you", "verified": False}
        )
        await _until_done(r, 1)
        assert srv.owner_seen is None
        r2, w2 = await _talk(settings.ahmad_pipe, {"type": "hear", "id": 2, "text": "how are you"})
        await _until_done(r2, 2)
        assert srv.owner_seen is not None
        w.close()
        w2.close()


async def test_the_warning_and_the_brief_are_kept_before_and_after_the_brief_is_written(srv, conn):
    during = []

    async def brief(a):
        during.append((held(conn), get_state(conn, "brief.last")))
        return "Good morning. Here is your brief."

    srv.a.skills.read_brief = brief
    srv.clients.add(Frontend(lambda: None))
    assert await srv.nudge(at(9)) == 2
    assert len(during[0][0]) == 1 and "15 percent" in during[0][0][0]  # kept before the brief was awaited
    assert during[0][1] == ""  # and not yet marked as said
    assert get_state(conn, "brief.last") == at(9).date().isoformat() and len(held(conn)) == 2


async def test_a_brief_that_fails_loses_nothing_and_is_tried_again_after_a_quarter_of_an_hour(srv, conn):
    tries = []

    async def broken(a):
        tries.append(1)
        raise RuntimeError("weather service fell over")

    srv.a.skills.read_brief = broken
    srv.clients.add(Frontend(lambda: None))
    with pytest.raises(RuntimeError):
        await srv.nudge(at(9))
    assert len(held(conn)) == 1 and "15 percent" in held(conn)[0]  # the warning was kept
    assert get_state(conn, "brief.last") == ""  # nothing used up
    audits = conn.execute("SELECT COUNT(*) FROM audit WHERE kind='message.owner'").fetchone()[0]
    assert audits == 0

    soon = at(9) + timedelta(minutes=1)
    srv.owner_seen = soon
    assert await srv.nudge(soon) == 0 and len(tries) == 1  # not every minute

    later = at(9) + timedelta(minutes=15)
    srv.owner_seen = later

    async def fixed(a):
        return "Good morning. Here is your brief."

    srv.a.skills.read_brief = fixed
    assert await srv.nudge(later) == 1
    assert held(conn)[1] == "Good morning. Here is your brief."
    assert get_state(conn, "brief.last") == at(9).date().isoformat()
