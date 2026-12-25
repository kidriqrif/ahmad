"""The calendar, with made-up calendars only: nothing here goes to the network."""

from datetime import datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from ahmad import agenda, skills
from ahmad.assistant import CALENDAR_UNVERIFIED, Assistant
from ahmad.core import doctor
from ahmad.core.config import Settings
from ahmad.intents import normalise
from ahmad.policy import Action, Failed

ADDRESS = "https://calendar.google.com/calendar/ical/someone/private-s3cret/basic.ics"
NOW = datetime.now().astimezone()
DAY = NOW.date() + timedelta(days=1)  # "tomorrow"
CLIENT = httpx.AsyncClient


def cal(*events: str) -> bytes:
    body = "".join(
        f"BEGIN:VEVENT\nUID:{i}@test\nDTSTAMP:20260101T000000Z\n{e}\nEND:VEVENT\n"
        if "UID:" not in e
        else f"BEGIN:VEVENT\nDTSTAMP:20260101T000000Z\n{e}\nEND:VEVENT\n"
        for i, e in enumerate(events)
    )
    text = f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\n{body}END:VCALENDAR\n"
    return text.replace("\n", "\r\n").encode()


def at(hour: int, days: int = 0) -> str:
    return f"{DAY + timedelta(days=days):%Y%m%d}T{hour:02d}0000"


def on(days: int = 0) -> str:
    return f";VALUE=DATE:{DAY + timedelta(days=days):%Y%m%d}"


def parse(data: bytes, target: str = "tomorrow", mode: str = "span") -> dict:
    start, end, _ = agenda._span(target, NOW)
    return agenda._parse(data, start, end, mode)


def titles(got: dict) -> list[str]:
    return [t for _, t in got["events"]]


def serve(monkeypatch, handler) -> None:
    monkeypatch.setattr(httpx, "AsyncClient", lambda: CLIENT(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize(
    ("said", "target"),
    [
        ("What's on my calendar today?", "today"),
        ("what's on my calendar", "today"),
        ("what is on my calendar for this week", "this week"),
        ("what's on my calendar on Friday", "friday"),
        ("what do I have tomorrow", "tomorrow"),
        ("what do I have on my calendar tomorrow", "tomorrow"),
        ("am I free tomorrow", "tomorrow"),
        ("what's on tomorrow", "tomorrow"),
        ("when's my next meeting", "next meeting"),
        ("what's my next event", "next event"),
        ("my next meeting", "next meeting"),
    ],
)
def test_the_words_that_ask_for_the_calendar(said, target):
    action = skills.match(normalise(said))
    assert (action.kind, action.target) == ("read.calendar", target)


@pytest.mark.parametrize(
    "said",
    [
        "what do i have to do tomorrow",
        "am i free to leave",
        "whats on tv today",
        "whats on my to do list",
        "when is my next meeting with the bank",
        "whats today",
    ],
)
def test_other_sentences_are_not_the_calendar(said):
    action = skills.match(said)
    assert action is None or action.kind != "read.calendar"


def test_all_day_events_end_the_day_before_their_end_date():
    data = cal(
        f"DTSTART{on(-1)}\nDTEND{on()}\nSUMMARY:Yesterday only",
        f"DTSTART{on()}\nDTEND{on(1)}\nSUMMARY:Holiday",
        f"DTSTART{on(1)}\nSUMMARY:Day after",
        f"DTSTART{on(-1)}\nDTEND{on(2)}\nSUMMARY:Trip",
    )
    got = parse(data)
    assert titles(got) == ["Trip", "Holiday"] and len(got["events"][1][0]) == 10


def test_repeats_exceptions_and_cancelled_ones():
    weekly = f"DTSTART:{at(9, -14)}\nDTEND:{at(10, -14)}\nRRULE:FREQ=WEEKLY\nSUMMARY:Class"
    assert titles(parse(cal(f"UID:a\n{weekly}"))) == ["Class"]
    assert not parse(cal(f"UID:a\n{weekly}\nEXDATE:{at(9)}"))["total"]
    one = f"UID:a\nRECURRENCE-ID:{at(9)}\nDTSTART:{at(9)}\nSUMMARY:Class"
    assert not parse(cal(f"UID:a\n{weekly}", f"{one}\nSTATUS:CANCELLED"))["total"]
    moved = parse(cal(f"UID:a\n{weekly}", f"UID:a\nRECURRENCE-ID:{at(9)}\nDTSTART:{at(15)}\nSUMMARY:Moved"))
    assert titles(moved) == ["Moved"] and moved["events"][0][0].startswith(f"{DAY}T15")
    assert not parse(cal(f"DTSTART:{at(9)}\nSTATUS:CANCELLED\nSUMMARY:Off"))["total"]


def test_times_are_the_laptops_and_titles_are_plain_and_short():
    data = cal(
        f"DTSTART:{at(12)}Z\nDURATION:PT1H\nSUMMARY:{'x' * 200}",
        f"DTSTART;TZID=Asia/Tokyo:{at(12)}\nSUMMARY:Tokyo\x1b\u202e call.",
    )
    start, end, _ = agenda._span("this week", NOW)
    got = agenda._parse(data, start - timedelta(days=3), end + timedelta(days=3), "span")
    tokyo, utc = got["events"]
    assert tokyo[1] == "Tokyo call" and utc[1] == "x" * agenda.TITLE_CHARS
    local = datetime.fromisoformat(f"{DAY}T12:00:00+09:00").astimezone()
    assert datetime.fromisoformat(tokyo[0]) == local


def test_the_next_meeting_is_timed_and_the_next_event_may_be_all_day():
    data = cal(f"DTSTART{on()}\nSUMMARY:Holiday", f"DTSTART:{at(9, 3)}\nSUMMARY:Standup")
    assert titles(parse(data, "next meeting", "meeting")) == ["Standup"]
    assert titles(parse(data, "next event", "next"))[0] == "Holiday"


@pytest.mark.parametrize("data", [b"", b"<html>sign in</html>", cal(f"DTSTART:{at(9)}")[:-20]])
def test_what_is_not_a_whole_calendar_is_not_an_empty_one(data):
    with pytest.raises(ValueError):
        parse(data)


async def test_it_is_said_through_the_child_process(monkeypatch):
    events = [f"DTSTART:{at(h)}\nSUMMARY:Thing {h}" for h in range(9, 16)]
    serve(monkeypatch, lambda r: httpx.Response(200, content=cal(f"DTSTART{on()}\nSUMMARY:Holiday", *events)))
    out = await agenda.answer(ADDRESS, Action("read.calendar", target="tomorrow"))
    assert out.startswith(
        "You've got 8 things on your calendar tomorrow: Holiday, all day, then Thing 9 at 9 a.m."
    )
    assert out.endswith("Thing 12 at noon, and 3 more.")
    out = await agenda.answer(ADDRESS, Action("read.calendar", target="next meeting"))
    assert out == "Your next meeting is Thing 9, tomorrow at 9 a.m."
    serve(monkeypatch, lambda r: httpx.Response(200, content=cal()))
    out = await agenda.answer(ADDRESS, Action("read.calendar", target="today"))
    assert out == "There's nothing on your calendar today."


async def test_a_rule_that_repeats_every_second_is_cut_off(monkeypatch):
    bomb = cal("DTSTART:19700101T000000\nRRULE:FREQ=SECONDLY\nSUMMARY:boom")
    serve(monkeypatch, lambda r: httpx.Response(200, content=bomb))
    monkeypatch.setattr(agenda, "PARSE_WAIT", 3)
    with pytest.raises(Failed, match=agenda.UNREADABLE):
        await agenda.answer(ADDRESS, Action("read.calendar", target="next event"))


@pytest.mark.parametrize(
    "address",
    [
        ADDRESS.replace("https", "http"),
        ADDRESS.replace("calendar.google.com", "calendar.google.com.evil.example"),
        ADDRESS.replace("calendar.google.com", "evil.example"),
        ADDRESS.replace("//", "//user:pw@"),
        ADDRESS.replace(".com/", ".com:8443/"),
        "nonsense\x00",
    ],
)
async def test_only_googles_own_address_is_fetched(monkeypatch, address):
    serve(monkeypatch, lambda r: pytest.fail("fetched"))
    with pytest.raises(Failed, match=agenda.UNREADABLE):
        await agenda._fetch(address)


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(302, headers={"location": "https://evil.example/"}),
        httpx.Response(404, text="private-s3cret"),
        httpx.Response(200, content=b"x" * 101),
        httpx.ConnectError(f"no route to {ADDRESS}"),
    ],
)
async def test_a_bad_fetch_says_one_line_and_keeps_the_address(monkeypatch, caplog, reply):
    seen = []

    def handler(request):
        seen.append(request.url.host)
        if isinstance(reply, Exception):
            raise reply
        return reply

    serve(monkeypatch, handler)
    monkeypatch.setattr(agenda, "MAX_BYTES", 100)
    caplog.set_level("DEBUG")
    with pytest.raises(Failed) as e:
        await agenda._fetch(ADDRESS)
    assert str(e.value) == agenda.UNREADABLE and seen == ["calendar.google.com"]
    assert e.value.__suppress_context__ and "s3cret" not in caplog.text


@pytest.mark.parametrize(
    ("verified", "heard", "allowed"),
    [(True, {}, True), (False, {}, False), (False, {"call": True}, True), (False, {"texted": True}, True)],
)
async def test_who_hears_it_and_what_is_kept(settings, conn, monkeypatch, verified, heard, allowed):
    settings.google_calendar_ics_url = SecretStr(ADDRESS)
    serve(monkeypatch, lambda r: httpx.Response(200, content=cal(f"DTSTART:{at(9)}\nSUMMARY:Dentist")))
    a = Assistant(settings, conn, {})
    trace = {}
    out = [x async for x in a.hear("what's on tomorrow", verified, trace, **heard)]
    if not allowed:
        assert out == [CALENDAR_UNVERIFIED] and not a.history
        return
    assert "Dentist at 9 a.m." in out[0] and trace["private"] is True
    neutral = "I looked at your calendar and told you the result."
    assert a.history[-1] == {"role": "assistant", "content": neutral, "private": True}
    kept = str([tuple(r) for r in conn.execute("SELECT * FROM audit")])
    assert "Dentist" not in kept and "s3cret" not in kept


async def test_not_set_up_says_what_to_do(settings, conn):
    a = Assistant(settings, conn, {})
    assert [x async for x in a.hear("am i free tomorrow", True)] == [agenda.NOT_SET]


async def test_the_child_that_reads_the_calendar_gets_none_of_cores_keys(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "s3cret")
    start, seen = agenda.asyncio.create_subprocess_exec, []

    async def spy(*args, **how):
        seen.append(how["env"])
        return await start(*args, **how)

    monkeypatch.setattr(agenda.asyncio, "create_subprocess_exec", spy)
    begin, end, _ = agenda._span("tomorrow", NOW)
    got = await agenda._events(cal(f"DTSTART:{at(9)}\nSUMMARY:Dentist"), begin, end, "span")
    assert titles(got) == ["Dentist"] and "PATH" in seen[0] and "s3cret" not in str(seen)


async def test_one_that_began_before_the_day_asked_is_said_so(monkeypatch):
    data = cal(f"DTSTART:{at(9, -3)}\nDTEND:{at(9, 1)}\nSUMMARY:Camp")
    serve(monkeypatch, lambda r: httpx.Response(200, content=data))
    out = await agenda.answer(ADDRESS, Action("read.calendar", target="tomorrow"))
    assert out == "You've got one thing on your calendar tomorrow: Camp, which started earlier."


@pytest.mark.parametrize(
    ("address", "ok"), [("", True), (ADDRESS, True), (ADDRESS.replace("google", "evil"), False)]
)
def test_doctor_says_whether_it_is_set_up_and_never_the_address(monkeypatch, address, ok):
    monkeypatch.setattr(doctor, "Settings", lambda: Settings(_env_file=None, google_calendar_ics_url=address))
    check = doctor._calendar()
    assert check.ok is ok and "s3cret" not in check.detail + check.fix
