"""The screens at night: when they are dimmed, and that each always gets its brightness back. No real screen
is touched."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from ahmad.voice import dimmer


@pytest.fixture
def room(monkeypatch, tmp_path):
    """Two screens, a clock and an owner. `idle` is how long nobody touched anything."""
    r = SimpleNamespace(
        screens={"laptop": [80, 0], "tv": [60, 5]}, deaf=set(), idle=0.0, input=1, now=1000.0,
        hour=23, minute=0, on=True, path=tmp_path / "brightness.json", video=False,
    )  # fmt: skip

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 31, r.hour, r.minute)

    def put(wanted):
        done = {k for k in wanted if k in r.screens and k not in r.deaf}
        for k in done:
            r.screens[k][0] = wanted[k]
        return done

    async def wanted():
        return r.on

    monkeypatch.setattr(dimmer, "datetime", Clock)
    monkeypatch.setattr(dimmer, "time", SimpleNamespace(monotonic=lambda: r.now))
    monkeypatch.setattr(dimmer.win32, "idle", lambda: r.idle)
    monkeypatch.setattr(dimmer.win32, "last_input", lambda: r.input)
    monkeypatch.setattr(dimmer.win32, "display_held", lambda: r.video)
    monkeypatch.setattr(
        dimmer, "read", lambda: {k: tuple(v) for k, v in r.screens.items() if k not in r.deaf}
    )
    monkeypatch.setattr(dimmer, "put", put)
    r.begin = lambda: dimmer.Dimmer(r.path, wanted, lambda _: None)
    r.d = r.begin()

    async def wait(seconds, touch=False):
        r.now += seconds
        r.idle = 0.0 if touch else r.idle + seconds
        r.input += touch
        await r.d.look()
        return [v[0] for v in r.screens.values()]

    r.wait = wait
    return r


async def test_ten_quiet_minutes_dim_every_screen_and_a_touch_brings_them_back(room):
    assert await room.wait(599) == [80, 60]
    assert await room.wait(1) == [0, 5]
    assert await room.wait(3000) == [0, 5]
    assert await room.wait(5, touch=True) == [80, 60] and not room.path.exists()
    assert await room.wait(600) == [0, 5]  # and again


@pytest.mark.parametrize(
    ("hour", "minute", "dark"),
    [
        (21, 59, False),
        (22, 9, False),
        (22, 10, True),
        (3, 0, True),
        (6, 59, True),
        (7, 0, False),
        (14, 0, False),
    ],
)
async def test_only_quiet_minutes_of_the_night_count(room, hour, minute, dark):
    room.hour, room.minute = hour, minute
    assert (await room.wait(5000) == [0, 5]) is dark


async def test_after_seven_they_stay_dark_until_the_first_touch(room):
    await room.wait(600)
    room.hour = 8
    assert await room.wait(9000) == [0, 5]
    assert await room.wait(60, touch=True) == [80, 60]
    assert await room.wait(9000) == [80, 60]


async def test_a_video_keeps_them_bright_and_the_ten_minutes_start_when_it_ends(room):
    room.video = True
    assert await room.wait(5000) == [80, 60]
    room.video = False
    assert await room.wait(599) == [80, 60]
    assert await room.wait(1) == [0, 5]


async def test_a_restart_does_not_leave_a_screen_dark(room):
    await room.wait(600)
    room.d = room.begin()
    assert await room.wait(5) == [0, 5]
    assert await room.wait(5, touch=True) == [80, 60]


async def test_a_screen_that_does_not_listen_gets_its_brightness_later(room):
    await room.wait(600)
    room.deaf.add("tv")
    assert await room.wait(5, touch=True) == [80, 5] and json.loads(room.path.read_text())["before"] == {
        "tv": 60
    }
    room.deaf.clear()
    assert await room.wait(1) == [80, 60] and not room.path.exists()


async def test_what_was_dark_already_or_is_turned_off_is_left_alone(room):
    room.screens["tv"][0] = 5
    room.on = False
    assert await room.wait(600) == [80, 5]
    room.on = True
    assert await room.wait(60) == [0, 5]
    assert await room.wait(5, touch=True) == [80, 5]


async def test_a_file_that_makes_no_sense_is_no_brightness(room):
    room.path.write_text("[1, 2")
    assert room.begin().before == {}


async def test_a_touch_right_after_the_dimming_or_during_a_restart_counts(room):
    await room.wait(600)
    assert await room.wait(0.1, touch=True) == [80, 60]
    await room.wait(600)
    room.input += 1  # while the voice program was not running
    room.d = room.begin()
    assert await room.wait(5) == [80, 60]


async def test_a_touch_while_core_is_asked_stops_the_dimming(room):
    async def slow():
        room.input += 1
        return True

    room.d.wanted = slow
    assert await room.wait(600) == [80, 60]


async def test_a_video_that_begins_while_core_is_asked_stops_the_dimming(room):
    async def slow():
        room.video = True
        return True

    room.d.wanted = slow
    assert await room.wait(600) == [80, 60]


async def test_turning_it_off_brings_the_screens_back_and_no_answer_does_not(room):
    await room.wait(600)
    room.on = None  # core is restarting
    assert await room.wait(60) == [0, 5]
    room.on = False
    assert await room.wait(5) == [80, 60]


async def test_a_screen_that_missed_the_dimming_is_dimmed_later_and_an_unplugged_one_holds_up_nothing(
    room, monkeypatch
):
    real = dimmer.put
    monkeypatch.setattr(dimmer, "put", lambda wanted: real({k: v for k, v in wanted.items() if k != "tv"}))
    assert await room.wait(600) == [0, 60]
    monkeypatch.setattr(dimmer, "put", real)
    assert await room.wait(60) == [0, 5]
    tv = room.screens.pop("tv")
    assert await room.wait(5, touch=True) == [80]
    assert await room.wait(600) == [0]  # the other one is dimmed all the same
    room.screens["tv"] = tv
    assert await room.wait(5, touch=True) == [80, 60]
