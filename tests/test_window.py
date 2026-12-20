import asyncio
import json
import time
import tkinter as tk
import types
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest

from ahmad import window
from ahmad.assistant import Assistant
from ahmad.core import pipes, win32
from ahmad.core.store import now
from ahmad.server import Server
from ahmad.voice.client import CoreClient
from ahmad.window import Chat

ME = win32.current_sid()


@pytest.fixture(scope="module")
def tk_root():
    """One Tk for the whole module: making several in a row sometimes fails to find init.tcl."""
    try:
        r = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"no Tk on this machine: {e}")
    r.withdraw()
    yield r
    r.destroy()


@pytest.fixture
def root(tk_root):
    w = tk.Toplevel(tk_root)
    yield w
    w.destroy()


def transcript(chat):
    return chat.log.get("1.0", "end")


async def until(root, check, what):
    """Let Tk and the server's loop run until `check()` holds."""
    end = time.monotonic() + 5
    while not check():
        assert time.monotonic() < end, f"never saw: {what}"
        root.update()
        await asyncio.sleep(0.03)


async def test_a_typed_message_is_answered_and_a_reminder_summons_the_window(
    root, settings, conn, brains, monkeypatch
):
    summoned = []
    monkeypatch.setattr(Chat, "summon", lambda self: summoned.append(1))
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        chat = Chat(root, CoreClient(settings.ahmad_pipe))
        await until(root, lambda: "Connected" in transcript(chat), "connected")
        chat.entry.insert(0, "how are you")
        chat.on_enter()
        assert "you: how are you" in transcript(chat) and chat.entry.get() == ""
        await until(root, lambda: "ahmad: from nim" in transcript(chat), "the answer")
        assert not summoned  # an answer to you does not pull the window forward
        await until(root, lambda: srv.clients, "the alert subscription")
        conn.execute("INSERT INTO reminders(due, text, created) VALUES (?,?,?)", (now(), "call mum", now()))
        assert await srv.deliver_due() == 1
        await until(root, lambda: "ahmad: call mum" in transcript(chat), "the reminder")
        assert summoned == [1]
        chat.close()


async def test_a_message_with_no_core_running_says_so_and_nothing_crashes(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))  # nothing is serving this pipe
    chat.entry.insert(0, "anyone there")
    chat.on_enter()
    await until(root, lambda: "couldn't reach Ahmad's core" in transcript(chat), "the note")
    chat.close()


async def test_the_window_reconnects_when_core_comes_up_later(root, settings, conn, brains, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))
    await asyncio.sleep(0.2)
    assert "Connected" not in transcript(chat)
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        await until(root, lambda: "Connected" in transcript(chat), "connected after core started")
        chat.close()


async def test_the_first_failure_to_reach_core_is_reported_once(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))  # nothing is serving this pipe
    await until(root, lambda: "not reachable yet" in transcript(chat), "the first note")
    await asyncio.sleep(0.3)  # several more tries
    assert transcript(chat).count("not reachable yet") == 1
    chat.close()


async def test_a_line_longer_than_core_accepts_is_kept_in_the_entry(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))
    chat.entry.insert(0, "x" * (window.MAX_TEXT + 1))
    chat.on_enter()
    assert len(chat.entry.get()) == window.MAX_TEXT + 1
    assert "you:" not in transcript(chat) and "limit is 2000" in transcript(chat)
    chat.close()


def test_the_default_client_uses_the_owners_own_pipe_setting(monkeypatch):
    elsewhere = r"\\.\pipe\ahmad-test-elsewhere"
    monkeypatch.setenv("AHMAD_PIPE", elsewhere)
    assert CoreClient().pipe == elsewhere
    monkeypatch.delenv("AHMAD_PIPE")
    assert CoreClient().pipe == pipes.CORE_PIPE


async def test_a_voice_turn_shows_in_the_window_without_pulling_it_forward(
    root, settings, conn, brains, monkeypatch
):
    summoned = []
    monkeypatch.setattr(Chat, "summon", lambda self: summoned.append(1))
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        chat = Chat(root, CoreClient(settings.ahmad_pipe))
        await until(root, lambda: srv.clients, "the alert subscription")
        voice = CoreClient(settings.ahmad_pipe)  # the voice daemon is another client of the same core
        await voice.connect(alerts=True)
        assert [x async for x in voice.ask("how are you", voice=True)] == ["from nim"]
        await until(root, lambda: "you (voice): how are you" in transcript(chat), "what was heard")
        await until(root, lambda: "ahmad: from nim" in transcript(chat), "what was said")
        assert not summoned
        await voice.close()
        chat.close()


SAMPLE = {
    "at": "2026-12-21T09:30:00+00:00",
    "core": {"halted": False, "uptime_s": 3 * 3600 + 12 * 60 + 5},
    "links": {"telegram": True, "calendar": False, "youtube": True, "ringer": False, "nvidia": True},
    "approvals": {"waiting": 2, "urgent": 1, "oldest_s": 4 * 60 + 10},
    "reminders": [
        {"due": "2026-12-21T09:30:00+00:00", "text": "call mum"},
        {"due": "2026-12-21T17:00:00+00:00", "text": "x" * 200},
    ],
    "videos": {
        "configured": True,
        "privacy": "unlisted",
        "today": 1,
        "cap": 3,
        "counts": {"making": 0, "rendered": 1, "uploaded": 4, "failed": 2},
        "posts": {
            "facebook": {"waiting": 1, "posted": 3, "failed": 0},
            "tiktok": {"waiting": 0, "posted": 2, "failed": 5},
        },
        "recent": [
            {
                "id": 7,
                "state": "uploaded",
                "title": "Cats",
                "link": "https://youtu.be/abc",
                "at": "2026-12-21T08:00:00+00:00",
            },
            {"id": 6, "state": "failed", "title": "Dogs", "link": "", "at": "bad time"},
        ],
    },
    "activity": {
        "day": {"total": 120, "refused": 3, "failed": 1},
        "recent": [
            {"ts": "2026-12-21T09:29:00+00:00", "actor": "owner", "kind": "skill.note", "decision": "ok"}
        ],
    },
}


def rows(tree):
    return [tuple(str(x) for x in tree.item(i, "values")) for i in tree.get_children()]


def local(h, m):
    """A UTC time on the sample day as the machine's own clock shows it. It goes through the C library, not
    through datetime, so it does not repeat how the window does it and it follows the machine's timezone."""
    return time.localtime(datetime(2026, 12, 21, h, m, tzinfo=UTC).timestamp())


def day(t):
    return date(t.tm_year, t.tm_mon, t.tm_mday)


TODAY = day(local(9, 30))  # the tests' "today": the local date of the sample's own time


def at(h, m):
    """What the window should show for that UTC time on the sample day: HH:MM on TODAY, else with the date."""
    t = local(h, m)
    return time.strftime("%H:%M" if day(t) == TODAY else "%d %b %H:%M", t)


def test_a_time_shows_its_date_unless_it_is_today(monkeypatch):
    iso, here = "2026-12-21T09:30:00+00:00", local(9, 30)
    plain, dated = time.strftime("%H:%M", here), time.strftime("%d %b %H:%M", here)
    assert dated.endswith(plain) and len(dated) > len(plain)
    assert window.local_when(iso, today=TODAY) == plain == at(9, 30)
    for days in (-7, -1, 1, 3):  # a video from last week, yesterday's activity, a reminder due in 3 days
        assert window.local_when(iso, today=TODAY + timedelta(days=days)) == dated
    monkeypatch.setattr(window, "local_today", lambda: TODAY)
    assert window.local_when(iso) == plain  # with no "today" given, the machine's date is asked for
    monkeypatch.undo()
    before = date.today()
    assert before <= window.local_today() <= date.today()


def test_the_dashboard_helpers_say_things_plainly():
    assert window.fmt_uptime(3 * 3600 + 12 * 60 + 5) == "up 3h 12m"
    assert (window.fmt_uptime(59), window.fmt_uptime(25 * 3600 + 60)) == ("up 0m", "up 1d 1h")
    assert [window.fmt_age(s) for s in (None, 5, 4 * 60 + 10, 2 * 3600 + 300, 90000)] == [
        "-",
        "under 1 min",
        "4 min",
        "2h 5m",
        "1d 1h",
    ]
    assert window.fmt_uptime(-5) == "up 0m" and window.fmt_age(-5) == "under 1 min"  # never "up -1d 23h"
    assert window.fmt_uptime(10**12) == "up 11574074d 1h" and window.fmt_age(10**12) == "11574074d 1h"
    assert window.local_when("bad time") == "bad time" and window.local_when(None) == "-"
    assert window.fmt_posts({"tiktok": {"posted": 2}}) == "Tiktok: 2 posted, 0 waiting, 0 failed"  # no crash
    assert window.clip("a\nb" * 100, 10) == "a ba ba b\u2026" and len(window.clip("x" * 200)) == 80
    assert window.fmt_posts(SAMPLE["videos"]["posts"]) == (
        "Facebook: 3 posted, 1 waiting, 0 failed\nTiktok: 2 posted, 0 waiting, 5 failed"
    )
    assert window.fmt_posts({}) == "" and window.fmt_posts(None) == ""
    assert window.status_of(SAMPLE) == (window.GREEN, "Running")
    halted = {**SAMPLE, "core": {"halted": True, "uptime_s": 1}}
    assert window.status_of(halted) == (window.RED, "Halted: 'stop everything' was used")
    assert window.status_of(None) == (window.GREY, "Core not reachable")


async def fake_core(replies):
    """A core that answers each `dash` request with the next of `replies` (a list of lines to send)."""

    async def handle(r, w):
        while line := await r.readline():
            msg = json.loads(line)
            if msg.get("type") == "dash":
                for out in replies:
                    w.write(json.dumps(out(msg["id"]) if callable(out) else out).encode() + b"\n")
                await w.drain()

    pipe = rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}"
    return pipe, await pipes.serve(pipe, handle, allow=ME, limit=1024)


async def test_dash_returns_the_data_and_does_not_disturb_alerts():
    alert = {"type": "say", "id": None, "text": "stretch", "alert": True}
    stale = {"type": "say", "id": 99, "text": "stale"}
    pipe, server = await fake_core([alert, stale, lambda mid: {"type": "dash", "id": mid, "data": SAMPLE}])
    async with server:
        c = CoreClient(pipe)
        await c.connect()
        assert await c.dash() == SAMPLE
        assert await asyncio.wait_for(c.alerts.get(), 1) == "stretch" and c.alerts.empty()
        assert not c.replies  # the request left nothing behind
        await c.close()


async def test_dash_is_none_when_core_is_silent_or_not_connected():
    assert await CoreClient(rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}").dash() is None
    pipe, server = await fake_core([])  # hears the request and never answers
    async with server:
        c = CoreClient(pipe)
        await c.connect()
        assert await c.dash(timeout=0.2) is None
        assert not c.replies
        await c.close()


async def test_the_dashboard_tab_shows_what_core_sent(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(window, "local_today", lambda: TODAY)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))
    chat.dash.fill(SAMPLE)
    d = chat.dash
    assert d.status.cget("text") == "Running" and d.uptime.cget("text") == "up 3h 12m"
    assert [str(chip.cget("background")) for chip in d.chips.values()] == [
        window.GREEN,
        window.GREY,
        window.GREEN,
        window.GREY,
        window.GREEN,
    ]
    assert [d.v[k].cget("text") for k in ("Waiting", "Urgent", "Oldest waiting")] == ["2", "1", "4 min"]
    assert d.reminders.cget("text").split("\n") == [
        f"{at(9, 30)}  call mum",
        f"{at(17, 0)}  " + "x" * 79 + "\u2026",
    ]
    assert d.v["Privacy"].cget("text") == "unlisted" and d.v["Uploaded today"].cget("text") == "1 of 3"
    assert d.v["Counts"].cget("text") == "making 0, rendered 1, uploaded 4, failed 2"
    assert d.posts.cget("text").splitlines()[0] == "Facebook: 3 posted, 1 waiting, 0 failed"
    assert d.posts.winfo_manager() == "pack"
    assert rows(d.videos) == [("7", "uploaded", "Cats", at(8, 0)), ("6", "failed", "Dogs", "bad time")]
    assert [d.v[k].cget("text") for k in ("Total", "Refused", "Failed")] == ["120", "3", "1"]
    assert rows(d.activity) == [(at(9, 29), "owner", "skill.note", "ok")]
    no_posts = {**SAMPLE, "videos": {k: v for k, v in SAMPLE["videos"].items() if k != "posts"}}
    d.fill(no_posts)  # an older core sends no "posts", and a core with no platform on sends {}
    assert d.posts.winfo_manager() == "" and d.v["Uploaded today"].cget("text") == "1 of 3"
    d.fill({**SAMPLE, "videos": {**SAMPLE["videos"], "posts": {}}})
    assert d.posts.winfo_manager() == ""
    d.fill(SAMPLE)
    opened = []
    monkeypatch.setattr(window.webbrowser, "open", opened.append)
    first, second = d.videos.get_children()
    d.links[second] = "http://insecure.example"
    for row in (second, "none", first):  # only a row holding an https link opens anything
        d.videos.identify_row = lambda y, row=row: row  # a withdrawn window has no layout to hit-test
        d.open_link(types.SimpleNamespace(y=0))
    assert opened == ["https://youtu.be/abc"]
    chat.close()


async def test_an_unreachable_core_shows_the_grey_state_and_blanks(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))
    chat.dash.fill(SAMPLE)
    chat.dash.fill(None)
    d = chat.dash
    assert d.status.cget("text") == "Core not reachable" and str(d.dot.cget("foreground")) == window.GREY
    assert {str(chip.cget("background")) for chip in d.chips.values()} == {window.GREY}
    assert d.v["Waiting"].cget("text") == "-" and d.uptime.cget("text") == ""
    assert not rows(d.videos) and not rows(d.activity) and not d.links and d.posts.winfo_manager() == ""
    chat.close()


class FakeCore:
    """Stands in for CoreClient with no pipe: it never connects, counts `dash()` requests and answers each
    with `reply`, or, when silent, holds them until it is closed."""

    connected = False

    def __init__(self, reply=SAMPLE, silent=False):
        self.reply, self.silent, self.asked = reply, silent, 0
        self.release = asyncio.Event()

    async def connect(self, alerts=False):
        raise OSError("this fake core is never reachable")

    async def dash(self):
        self.asked += 1
        if self.silent:
            await self.release.wait()
            return None
        return self.reply

    async def close(self):
        self.release.set()


async def settle(root, seconds):
    """Let Tk run for a short, fixed time."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        await asyncio.sleep(0.02)


def showing(chat, state):
    """The tab is selected, but whether the window is on screen is the screen's business; the test decides."""
    chat.dash_tab.winfo_viewable = lambda: state[0]


async def test_a_shape_the_window_does_not_understand_says_so_and_logs_once(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    traces = []
    monkeypatch.setattr(window.traceback, "print_exc", lambda: traces.append(1))
    chat = Chat(root, FakeCore())
    d = chat.dash
    for _ in range(3):  # three refreshes: window.log must not grow by a traceback every time
        chat.dash_asked = True
        chat.inbox.put(("dash", {"core": {}}))  # core answered, but this cannot be drawn
        chat.pump()
        assert d.status.cget("text") == "Dashboard data not understood" and not chat.dash_asked
    assert (
        traces == [1] and str(d.dot.cget("foreground")) == window.GREY and d.v["Waiting"].cget("text") == "-"
    )
    chat.inbox.put(("dash", SAMPLE))
    chat.pump()  # and a good answer after that draws again
    assert d.status.cget("text") == "Running"
    chat.inbox.put(("dash", None))
    chat.pump()  # no answer at all is still "not reachable"
    assert d.status.cget("text") == "Core not reachable"
    chat.close()


async def test_missing_optional_parts_still_draw(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, FakeCore())
    videos = {k: v for k, v in SAMPLE["videos"].items() if k != "recent"}
    videos["posts"] = {"tiktok": {"posted": 2}}  # no "waiting" or "failed"
    chat.dash.fill({**SAMPLE, "videos": videos, "activity": {"day": SAMPLE["activity"]["day"]}})
    d = chat.dash
    assert d.status.cget("text") == "Running" and not rows(d.videos) and not rows(d.activity)
    assert d.posts.cget("text") == "Tiktok: 2 posted, 0 waiting, 0 failed"
    chat.dash.fill(
        {
            **SAMPLE,
            "videos": {**SAMPLE["videos"], "recent": [{"id": 1, "state": "x", "title": "t", "at": "?"}]},
        }
    )
    assert d.status.cget("text") == "Running" and d.links[d.videos.get_children()[0]] == ""
    chat.close()


async def test_an_alert_brings_the_chat_tab_forward_from_the_dashboard(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    seen = []
    monkeypatch.setattr(Chat, "summon", lambda self: seen.append(self.tabs.index("current")))
    chat = Chat(root, FakeCore())
    chat.tabs.select(chat.dash_tab)
    chat.inbox.put(("alert", "call mum"))
    chat.pump()
    assert seen == [0] and "ahmad: call mum" in transcript(chat)  # on the Chat tab when the window is raised
    chat.close()


async def test_the_dashboard_is_asked_for_only_while_its_tab_is_on_screen(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(window, "DASH_EVERY", 0.05)
    core, state = FakeCore(), [True]
    chat = Chat(root, core)
    showing(chat, state)
    await settle(root, 0.4)
    assert core.asked == 0  # the Chat tab is the one showing
    chat.tabs.select(chat.dash_tab)
    await until(root, lambda: core.asked >= 3, "the first request and then more from the timer")
    state[0] = False  # minimized: the tab is still selected but nobody can see it
    await settle(root, 0.3)  # a request already on its way may still land
    seen = core.asked
    await settle(root, 0.4)
    assert core.asked == seen
    state[0] = True
    await until(root, lambda: core.asked > seen, "asking again once it is back on screen")
    chat.close()
    seen, tried = core.asked, []
    chat.refresh_dash = lambda: tried.append(1)  # core's loop is stopped now, so count the attempts instead
    await settle(root, 0.4)
    assert core.asked == seen and not tried  # a closed window stops its timer


async def test_a_silent_core_has_only_one_dashboard_request_outstanding(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(window, "DASH_EVERY", 0.05)
    core = FakeCore(silent=True)
    chat = Chat(root, core)
    showing(chat, [True])
    chat.tabs.select(chat.dash_tab)
    await settle(root, 0.6)  # a dozen timer ticks
    assert core.asked == 1
    chat.close()


async def test_selecting_the_dashboard_tab_asks_core_and_fills_it(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    pipe, server = await fake_core([lambda mid: {"type": "dash", "id": mid, "data": SAMPLE}])
    async with server:
        chat = Chat(root, CoreClient(pipe))
        await until(root, lambda: chat.core.connected, "connected")
        assert chat.dash.status.cget("text") == "Core not reachable"  # not asked while on the Chat tab
        chat.tabs.select(chat.dash_tab)
        await until(root, lambda: chat.dash.status.cget("text") == "Running", "the dashboard filled")
        focused = []
        chat.entry.focus_set = lambda: focused.append(1)
        chat.tabs.select(0)
        await until(root, lambda: focused, "the entry back in focus")
        chat.close()
