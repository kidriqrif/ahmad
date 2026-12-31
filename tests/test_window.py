import asyncio
import gc
import json
import time
import tkinter as tk
import types
import uuid
from datetime import UTC, date, datetime, timedelta
from tkinter import font as tkfont

import pytest

from ahmad import hud, window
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


@pytest.fixture(autouse=True)
def collect_tk_garbage():
    """Free the widgets a test destroyed here, on the main thread. Left for later, Python frees them on
    whatever thread allocates next, which can be a window's event-loop thread; their fonts and variables
    then call Tcl from that thread, which waits for the main thread, and that is waiting in `Chat.close`."""
    yield
    gc.collect()


@pytest.fixture
def root(tk_root):
    w = tk.Toplevel(tk_root)
    yield w
    w.destroy()


@pytest.fixture(autouse=True)
def free_screen(monkeypatch):
    """Whatever this computer has open in full screen does not matter to a test."""
    monkeypatch.setattr("ahmad.pill.covered", lambda: False)


def transcript(chat):
    return chat.log.get("1.0", "end")


async def until(root, check, what):
    """Let Tk and the server's loop run until `check()` holds."""
    end = time.monotonic() + 5
    while not check():
        assert time.monotonic() < end, f"never saw: {what}"
        root.update()
        await asyncio.sleep(0.03)


async def test_a_typed_message_is_answered_and_a_reminder_reaches_the_pill(
    root, settings, conn, brains, monkeypatch
):
    summoned = []
    monkeypatch.setattr(Chat, "summon", lambda self: summoned.append(1))
    monkeypatch.setattr(Chat, "focused", lambda self: False)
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
        assert not summoned and "call mum" in chat.pill.shown[1]  # the owner is in another program
        assert chat.is_open(chat.message) and "call mum" in chat.message.shown["title"]
        chat.close()


async def test_a_message_with_no_core_running_says_so_and_nothing_crashes(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))  # nothing is serving this pipe
    chat.entry.insert(0, "anyone there")
    chat.on_enter()
    await until(root, lambda: "couldn't reach Ahmad's background service" in transcript(chat), "the note")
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


async def test_the_owner_is_told_once_when_core_stays_away(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    monkeypatch.setattr(window, "DOWN_FOR", 0.3)
    monkeypatch.setattr(Chat, "focused", lambda self: False)  # in the tray, where a note is not seen
    chat = Chat(root, CoreClient(settings.ahmad_pipe))
    await until(root, lambda: chat.pill.alerts, "the alert")
    await settle(root, 0.4)
    assert list(chat.pill.alerts) == [window.STOPPED]
    chat.inbox.put(("alert", "Stretch."))

    async def connect(alerts=False):
        chat.core.connected = True

    core, chat.core = (
        chat.core,
        types.SimpleNamespace(connect=connect, connected=False, alerts=asyncio.Queue()),
    )
    await until(root, lambda: chat.pill.alerts == ["Stretch."], "core is back, and only that alert is over")
    assert chat.messages == ["Stretch."]
    chat.inbox.put(("alert", window.STOPPED))
    chat.take_back("Stretch.")
    await until(root, lambda: chat.messages, "the second outage")
    chat.take_back(window.STOPPED)
    assert not chat.messages and not chat.is_open(chat.message)
    chat.core = core
    chat.close()


async def test_time_asleep_is_not_time_without_core(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    monkeypatch.setattr(window, "DOWN_FOR", 0.3)
    monkeypatch.setattr(Chat, "focused", lambda self: False)
    tries = []
    monkeypatch.setattr(window.win32, "awake", lambda: 7.0)  # asleep: it stands still

    async def connect(alerts=False):
        tries.append(1)
        raise OSError

    client = CoreClient(settings.ahmad_pipe)
    client.connect = connect
    chat = Chat(root, client)
    await until(root, lambda: len(tries) > 12, "twice as many tries as an alert takes")
    await settle(root, 0.2)  # what the tries queued is shown
    assert not chat.pill.alerts
    chat.close()


async def test_a_full_details_page_fits_the_default_window(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    videos, recent = SAMPLE["videos"], SAMPLE["activity"]["recent"][0]
    full = {
        **SAMPLE,
        "approvals": {"waiting": 0, "urgent": 0, "oldest_s": None},  # or that page opens in front of Details
        "reminders": [{**SAMPLE["reminders"][0], "text": "word " * 20}] * 5,
        "videos": {
            **videos,
            "recent": [{**videos["recent"][0], "id": 123 + i} for i in range(6)],
            "posts": dict.fromkeys(("facebook", "instagram", "tiktok"), videos["posts"]["facebook"]),
        },
        "activity": {**SAMPLE["activity"], "recent": [{**recent, "actor": "core"}] * 12},
    }
    chat = Chat(root, FakeCore(full))
    d = chat.dash
    root.geometry("1180x630")  # what a laptop of 1920 by 1080 at 150% gets
    root.deiconify()
    chat.open_details()
    await until(root, lambda: d.reminders.winfo_width() > 1 and d.videos.get_children(), "the full page")
    await settle(root, 0.3)
    assert len(d.videos.get_children()) == 6 and len(d.activity.get_children()) == window.EVENTS
    assert d.details.winfo_reqheight() <= d.details.winfo_height()
    assert d.reminders.winfo_reqwidth() <= d.reminders.winfo_width()  # no word lost at the edge
    film, event = (t.item(t.get_children()[0], "values") for t in (d.videos, d.activity))
    assert film[:2] == ("123", "uploaded") and event[1] == "Ahmad"  # whole, as is a day that is not today
    assert (film[3], event[0]) == (
        window.local_when(videos["recent"][0]["at"]),
        window.local_when(recent["ts"]),
    )
    d.videos.focus_force()
    root.update()
    for data in (None, full):  # core was away, and the keyboard never left the table
        d.fill(data)
    assert d.videos.focus() == d.videos.get_children()[0]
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


async def test_a_voice_turn_is_not_written_out_in_the_window(root, settings, conn, brains, monkeypatch):
    summoned = []
    monkeypatch.setattr(Chat, "summon", lambda self: summoned.append(1))
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=ME)
    async with await srv.start():
        chat = Chat(root, CoreClient(settings.ahmad_pipe))
        await until(root, lambda: srv.clients, "the alert subscription")
        voice = CoreClient(settings.ahmad_pipe)  # the voice daemon is another client of the same core
        await voice.connect(alerts=True)
        await until(root, lambda: "Connected to Ahmad." in transcript(chat), "the connection note")
        assert [x async for x in voice.ask("how are you")] == ["from nim"]
        before = transcript(chat), chat.tabs.tabs()
        await settle(root, 0.4)
        assert (transcript(chat), chat.tabs.tabs()) == before and "how are you" not in before[0]
        assert "from nim" not in before[0]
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


def tags(tree, row):
    return tuple(tree.tk.splitlist(tree.item(row, "tags")))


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
    assert window.status_of(halted) == (window.RED, "Halted. Say 'carry on' to resume.")  # it names no cause
    assert window.status_of(None) == (window.GREY, "Ahmad's background service is not reachable")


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
    assert str(d.status.cget("fg")) == str(d.dot.cget("fg")) == window.GREEN
    assert [str(chip.cget("fg")) for chip in d.chips.values()] == [
        window.GREEN,
        window.GREY,
        window.GREEN,
        window.GREY,
        window.GREEN,
    ]
    # a service that is set up has a filled dot, one that is not has an empty one: not by colour alone
    assert [chip.cget("text") for chip in d.chips.values()] == [
        "\u25cf Telegram",
        "\u25cb Calendar",
        "\u25cf YouTube",
        "\u25cb Phone ring",
        "\u25cf Image maker",
    ]
    assert [d.v[k].cget("text") for k in ("Waiting", "Urgent", "Oldest waiting")] == ["2", "1", "4 min"]
    assert [str(d.v[k].cget("fg")) for k in ("Waiting", "Urgent", "Oldest waiting")] == [
        hud.TEXT,
        hud.AMBER,  # urgent turns amber because something is urgent
        hud.TEXT,
    ]
    assert d.reminders.cget("text").split("\n") == [
        f"{at(9, 30)}  call mum",
        f"{at(17, 0)}  " + "x" * 79 + "\u2026",
    ]
    assert d.v["Privacy"].cget("text") == "unlisted"
    assert d.v["Uploaded today"].cget("text") == "1 today"
    assert str(d.v["Uploaded today"].cget("fg")) == hud.TEXT
    assert d.v["Counts"].cget("text") == "making 0, rendered 1, uploaded 4, failed 2"
    assert d.posts.cget("text").splitlines()[0] == "Facebook: 3 posted, 1 waiting, 0 failed"
    assert d.posts.winfo_manager() == "pack"
    assert rows(d.videos) == [("7", "uploaded", "Cats", at(8, 0)), ("6", "failed", "Dogs", "bad time")]
    assert [tags(d.videos, r) for r in d.videos.get_children()] == [
        (),
        ("bad",),
    ]  # a failed video is red
    assert [d.v[k].cget("text") for k in ("Total", "Refused", "Failed")] == ["120", "3", "1"]
    assert [str(d.v[k].cget("fg")) for k in ("Total", "Refused", "Failed")] == [hud.TEXT, hud.AMBER, hud.RED]
    assert rows(d.activity) == [(at(9, 29), "owner", "skill.note", "ok")]
    quiet = {**SAMPLE, "activity": {"day": {"total": 5, "refused": 0, "failed": 0}, "recent": []}}
    d.fill({**quiet, "approvals": {"waiting": 0, "urgent": 0, "oldest_s": None}})
    calm = {str(d.v[k].cget("fg")) for k in ("Urgent", "Refused", "Failed")}
    assert calm == {hud.MUTED}  # a zero is never a warning
    assert d.v["Oldest waiting"].cget("text") == "-"
    d.fill(SAMPLE)
    noisy = {"ts": "2026-12-21T09:20:00+00:00", "actor": "ahmad", "kind": "text.send"}
    mixed = [
        {**noisy, "decision": "refused: no"},
        {**noisy, "decision": "send failed"},
        {**noisy, "decision": "ok"},
    ]
    d.fill({**SAMPLE, "activity": {**SAMPLE["activity"], "recent": mixed}})
    assert [tags(d.activity, r) for r in d.activity.get_children()] == [("warn",), ("bad",), ()]
    d.fill(SAMPLE)
    no_posts = {**SAMPLE, "videos": {k: v for k, v in SAMPLE["videos"].items() if k != "posts"}}
    d.fill(no_posts)  # an older core sends no "posts", and a core with no platform on sends {}
    assert d.posts.winfo_manager() == "" and d.v["Uploaded today"].cget("text") == "1 today"
    d.fill({**SAMPLE, "videos": {**SAMPLE["videos"], "posts": {}}})
    assert d.posts.winfo_manager() == ""
    d.fill(SAMPLE)
    opened = []
    monkeypatch.setattr(window.webbrowser, "open", opened.append)
    first, second = d.videos.get_children()
    d.links[second] = "http://insecure.example"
    for row in (second, "none", first):  # only a row holding an https link opens anything
        d.open_link(row)
    assert opened == ["https://youtu.be/abc"]
    d.pick_video()  # what the keyboard focus does, and a row chosen stays chosen when core answers again
    assert d.videos.focus() == d.videos.get_children()[0]
    d.videos.focus(d.videos.get_children()[1])
    d.fill(SAMPLE)
    assert (d.videos.focus(),) == d.videos.selection() == (d.videos.get_children()[1],)
    others = [{**v, "id": v["id"] + 100} for v in SAMPLE["videos"]["recent"]]
    for data in ({**SAMPLE, "videos": {**SAMPLE["videos"], "recent": others}}, None, SAMPLE):
        d.fill(data)  # the chosen video is gone
        assert not d.videos.focus()  # the keyboard is elsewhere: no row lights up by itself
    chat.close()


async def test_an_unreachable_core_shows_the_grey_state_and_blanks(root, settings, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, CoreClient(settings.ahmad_pipe))
    chat.dash.fill(SAMPLE)
    chat.dash.fill(None)
    d = chat.dash
    assert d.status.cget("text") == "Ahmad's background service is not reachable"
    assert str(d.dot.cget("fg")) == str(d.status.cget("fg")) == window.GREY
    assert {str(chip.cget("fg")) for chip in d.chips.values()} == {window.GREY}
    assert all(chip.cget("text").startswith("\u25cb") for chip in d.chips.values())
    assert d.v["Waiting"].cget("text") == "-" and d.uptime.cget("text") == ""
    assert {d.v[k].cget("text") for k in d.v} == {"-"}  # every number, with no stale one left
    assert {str(d.v[k].cget("fg")) for k in d.v} == {window.GREY}  # and no amber or red left over either
    assert d.reminders.cget("text") == "-"
    assert not rows(d.videos) and not rows(d.activity) and not d.links and d.posts.winfo_manager() == ""
    chat.close()


class FakeCore:
    """Stands in for CoreClient with no pipe: it never connects, counts `dash()` requests and answers each
    with `reply`, or, when silent, holds them until it is closed."""

    connected = False
    on_show = None  # the window sets it; a test calls it as core would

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
    monkeypatch.setattr(Chat, "refresh_dash", lambda self: None)  # no question of its own in between
    chat = Chat(root, FakeCore())
    d = chat.dash
    for _ in range(3):  # three refreshes: window.log must not grow by a traceback every time
        chat.dash_asked = True
        chat.inbox.put(("dash", {"core": {}}))  # core answered, but this cannot be drawn
        chat.pump()
        assert d.status.cget("text") == "Dashboard data not understood" and not chat.dash_asked
    # amber, not the grey of "not reachable": core did answer, so the window is what cannot cope
    assert traces == [1] and str(d.dot.cget("fg")) == str(d.status.cget("fg")) == window.AMBER
    assert d.v["Waiting"].cget("text") == "-"
    assert {str(chip.cget("fg")) for chip in d.chips.values()} == {window.GREY}  # the chips stay grey
    chat.inbox.put(("dash", SAMPLE))
    chat.pump()  # and a good answer after that draws again
    assert d.status.cget("text") == "Running"
    chat.inbox.put(("dash", None))
    chat.pump()  # no answer at all is still "not reachable"
    assert d.status.cget("text") == "Ahmad's background service is not reachable"
    assert str(d.status.cget("fg")) == window.GREY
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


async def test_an_alert_with_the_window_in_front_opens_the_message_tab(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    seen = []
    monkeypatch.setattr(root, "bell", lambda: seen.append(chat.tabs.select()))
    monkeypatch.setattr(Chat, "focused", lambda self: True)
    chat = Chat(root, FakeCore())
    for n in range(7):
        chat.inbox.put(("alert", f"call mum {n}"))
    chat.pump()
    assert seen[0] == str(chat.message) and len(seen) == 7  # in front when it rings
    assert "ahmad: call mum 0" in transcript(chat)  # nothing is lost when the tab closes
    shown = chat.message.shown["title"].split()
    assert shown[2] == "6" and len(chat.messages) == window.KEPT  # newest first, at most five
    assert chat.pill.shown is None  # the window itself is in front
    chat.close()


async def test_an_alert_waits_on_the_pill_until_it_is_clicked(root, monkeypatch):
    summoned, looking = [], [False]
    monkeypatch.setattr(Chat, "summon", lambda self: summoned.append(1))
    monkeypatch.setattr(Chat, "focused", lambda self: looking[0])
    chat = await opened(root, monkeypatch)
    chat.tabs.select(chat.chat_tab)
    chat.entry.insert(0, "a draft")
    chat.inbox.put(("alert", "call mum"))
    await settle(root, 0.3)
    assert chat.pill.shown == ("alert", "call mum", "") and chat.pill.top.winfo_viewable() and not summoned
    chat.pill.c.event_generate("<Button-1>", x=100, y=20)
    assert summoned == [1] and chat.tabs.select() == str(chat.message)
    looking[0] = True
    await settle(root, 0.3)
    assert chat.pill.shown is None and not chat.pill.top.winfo_viewable()
    chat.close()


@pytest.mark.parametrize("state", ["withdrawn", "iconic"])
async def test_an_answer_leaves_the_window_in_the_tray_or_on_the_taskbar(root, monkeypatch, state):
    chat = await opened(root, monkeypatch)
    root.focus_force()
    chat.entry.focus_force()  # the owner was typing to him just before
    root.update()
    root.state(state)
    root.update()
    for kind in ("say", "alert"):
        chat.inbox.put((kind, "your answer"))
    answer(chat, waiting(2, 1))
    await settle(root, 0.3)
    assert root.state() == state and chat.pill.shown[1] == "your answer"
    assert chat.is_open(chat.message)  # there when the owner opens it
    chat.close()


async def test_the_dashboard_is_asked_for_while_the_window_is_open(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(window, "DASH_EVERY", 0.05)
    core = FakeCore()
    chat = Chat(root, core)
    chat.tabs.select(chat.chat_tab)  # the tabs that come and go need the answer even when Home is not showing
    await until(root, lambda: core.asked >= 3, "the first request and then more from the timer")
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


async def test_the_window_asks_core_once_connected_and_fills_details(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 0.05)
    pipe, server = await fake_core([lambda mid: {"type": "dash", "id": mid, "data": SAMPLE}])
    async with server:
        chat = Chat(root, CoreClient(pipe))
        assert chat.dash.status.cget("text") == window.WAITING  # not asked before the first try to connect
        await until(root, lambda: chat.dash.status.cget("text") == "Running", "the dashboard filled")
        assert not chat.is_open(chat.stopped)  # no flash of "not reachable" at start
        focused = []
        chat.entry.focus_set = lambda: focused.append(1)
        chat.tabs.select(chat.chat_tab)
        await until(root, lambda: focused, "the entry back in focus")
        chat.close()


def luminance(colour):
    """The WCAG relative luminance of '#rrggbb'."""
    r, g, b = (int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_every_text_colour_reads_clearly_on_the_backgrounds_it_is_used_on():
    assert contrast("#ffffff", "#000000") == pytest.approx(21)  # the formula itself
    texts = (hud.TEXT, hud.BRIGHT, hud.MUTED, hud.GREY, hud.GREEN, hud.AMBER, hud.RED, hud.ACCENT)
    for fg in texts:
        # a pane over the brightest paint there could be, white
        tint = [int(hud.GLASS[i : i + 2], 16) * hud.SMOKE + 255 * (1 - hud.SMOKE) for i in (1, 3, 5)]
        glass = "#" + "".join(f"{round(v):02x}" for v in tint)
        for bg in (hud.BG, hud.PANEL, glass):
            assert contrast(fg, bg) >= 4.5, (fg, bg)
    for fg in (hud.TEXT, hud.BRIGHT, hud.AMBER, hud.RED):  # the colours a table row can have when selected
        assert contrast(fg, hud.SELECT) >= 4.5, fg


def test_a_cell_that_does_not_fit_ends_in_an_ellipsis(tk_root):
    hud.setup(tk_root)
    f = tkfont.Font(root=tk_root, font=hud.font(9))
    assert hud.fit("short", 400, f) == "short"  # what fits is left alone
    cut = hud.fit("a long video title " * 5, 120, f)
    assert cut.endswith("\u2026") and f.measure(cut) <= 120 and 1 < len(cut) < 40
    assert not cut[:-1].endswith(" ")  # no space before the ellipsis
    assert hud.fit("anything", 0, f) == "\u2026"  # no room at all


async def test_table_cells_are_cut_to_their_column_and_whole_again_when_it_widens(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(Chat, "refresh_dash", lambda self: None)  # no answer of its own in between
    chat = Chat(root, FakeCore())
    d = chat.dash
    long_title = "A very long title that will not fit " * 2
    recent = [
        {"id": 1, "state": "uploaded", "title": long_title, "link": "", "at": "2026-12-21T08:00:00+00:00"}
    ]
    d.fill({**SAMPLE, "videos": {**SAMPLE["videos"], "recent": recent}})
    d.videos.column("title", width=90)
    d.fit_rows(d.videos)
    shown = rows(d.videos)[0][2]
    assert shown.endswith("\u2026") and d.cell_font.measure(shown) <= 90 - 12
    (row,) = d.videos.get_children()
    assert d.videos.full[row][2] == window.clip(long_title)  # the whole text is kept
    d.videos.column("title", width=900)
    d.fit_rows(d.videos)
    assert rows(d.videos)[0][2] == window.clip(long_title)  # room again: nothing is cut
    d.videos.column("title", width=90)
    root.update()  # the table's own resize sends the idle fit
    d.fit_rows(d.videos)
    chat.close()
    d.fit_rows(types.SimpleNamespace(winfo_exists=lambda: False))  # a closed table is left alone


async def test_letting_go_of_a_dragged_column_separator_cuts_the_cells_again(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(Chat, "refresh_dash", lambda self: None)  # no answer of its own in between
    chat = Chat(root, FakeCore())
    d = chat.dash
    long_title = "A very long title that will not fit " * 2
    recent = [
        {"id": 1, "state": "uploaded", "title": long_title, "link": "", "at": "2026-12-21T08:00:00+00:00"}
    ]
    d.fill({**SAMPLE, "videos": {**SAMPLE["videos"], "recent": recent}})
    d.videos.column("title", width=900)  # as a drag does: the columns change, the table itself does not
    root.update()
    calls = []
    real = d.fit_rows
    monkeypatch.setattr(d, "fit_rows", lambda tree: (calls.append(tree), real(tree)))
    d.videos.column("title", width=90)
    root.update()
    calls.clear()  # whatever the column change sent by itself does not count
    d.videos.event_generate("<ButtonRelease-1>")
    d.videos.event_generate("<ButtonRelease-1>")  # a burst waits for one fit
    root.update()
    assert calls == [d.videos]
    shown = rows(d.videos)[0][2]
    assert shown.endswith("\u2026") and d.cell_font.measure(shown) <= 90 - 12
    chat.close()


async def test_a_fit_still_waiting_when_the_window_closes_is_no_background_error(tk_root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    errors = []
    tk_root.tk.createcommand("test_bgerror", lambda *args: errors.append(args))
    default = tk_root.tk.call("interp", "bgerror", "")  # so a stray error is recorded, not shown in a dialog
    tk_root.tk.call("interp", "bgerror", "", "test_bgerror")
    top = tk.Toplevel(tk_root)
    try:
        chat = Chat(top, FakeCore())
        tree = chat.dash.videos
        chat.dash.fit_soon(tree)  # now waiting for Tk to be idle
        waiting = tk_root.tk.splitlist(tk_root.tk.call("after", "info", tree.fit_id))[
            0
        ]  # the command it runs
        chat.close()
        top.destroy()
        tk_root.update()  # the idle time comes
        assert [e for e in errors if waiting in e[0]] == []  # no "invalid command name" for it
    finally:
        tk_root.tk.call("interp", "bgerror", "", default)
        tk_root.tk.deletecommand("test_bgerror")


async def test_the_header_dot_lines_up_with_the_status_text_in_every_state(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, FakeCore())
    d = chat.dash
    chat.open_details()
    halted = {**SAMPLE, "core": {"halted": True, "uptime_s": 1}}
    for data, odd in ((SAMPLE, False), (None, False), (None, True), (halted, False)):
        d.fill(data, odd=odd)
        root.update()
        assert d.dot.grid_info()["row"] == d.status.grid_info()["row"]  # one row, whatever the uptime says
        middle = lambda w: w.winfo_rooty() + w.winfo_height() / 2  # noqa: E731
        assert abs(middle(d.dot) - middle(d.status)) <= 1, (data and data["core"], odd)
    chat.close()


async def test_the_videos_table_always_says_how_to_open_a_video(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, FakeCore())
    d = chat.dash
    nothing = {**SAMPLE, "videos": {**SAMPLE["videos"], "recent": []}}
    for data in (None, SAMPLE, nothing):  # waiting or unreachable, full, and empty
        d.fill(data)
        (note,) = [
            w
            for w in d.videos.master.winfo_children()
            if isinstance(w, tk.Label) and w.cget("text").startswith("Double-click a video")
        ]
        assert note.winfo_manager() == "pack" and str(note.cget("fg")) == hud.MUTED
    chat.close()


async def test_an_empty_table_says_so_but_only_when_core_really_sent_nothing(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, FakeCore())
    d = chat.dash
    assert d.videos.hint.winfo_manager() == "" and d.activity.hint.winfo_manager() == ""  # still waiting
    nothing = {**SAMPLE, "videos": {**SAMPLE["videos"], "recent": []}}
    nothing["activity"] = {"day": SAMPLE["activity"]["day"], "recent": []}
    d.fill(nothing)
    assert d.videos.hint.cget("text") == "No videos yet" and d.videos.hint.winfo_manager() == "place"
    assert d.activity.hint.cget("text") == "No activity in the last 24 hours"
    assert d.activity.hint.winfo_manager() == "place"
    d.fill(SAMPLE)  # rows come back: the hints go
    assert d.videos.hint.winfo_manager() == "" and d.activity.hint.winfo_manager() == ""
    d.fill(nothing)
    d.fill(None)  # no answer is not "nothing happened"
    assert d.videos.hint.winfo_manager() == "" and d.activity.hint.winfo_manager() == ""
    chat.close()


async def test_the_dashboard_waits_quietly_until_core_has_answered_once(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, FakeCore(silent=True))
    d = chat.dash
    assert d.status.cget("text") == "Waiting for Ahmad..." == window.WAITING
    assert str(d.status.cget("fg")) == hud.MUTED and str(d.dot.cget("fg")) == hud.GREY
    assert {d.v[k].cget("text") for k in d.v} == {"-"} and d.uptime.cget("text") == ""  # blanks, no verdict
    chat.inbox.put(("dash", None))  # the first answer is a real failure: now it is "not reachable"
    chat.pump()
    assert d.status.cget("text") == "Ahmad's background service is not reachable"
    assert str(d.status.cget("fg")) == hud.GREY
    chat.inbox.put(("dash", SAMPLE))
    chat.pump()
    chat.inbox.put(("dash", None))
    chat.pump()  # and after an answer it never goes back to waiting
    assert d.status.cget("text") == "Ahmad's background service is not reachable"
    chat.close()


async def test_the_status_dot_is_grey_when_nothing_is_known_and_amber_for_data_it_cannot_read(
    root, monkeypatch
):
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, FakeCore())
    d = chat.dash
    dot = lambda: str(d.dot.cget("fg"))  # noqa: E731
    d.fill(SAMPLE)
    assert dot() == window.GREEN
    d.fill(None)
    assert dot() == window.GREY and str(d.status.cget("fg")) == window.GREY
    d.fill(SAMPLE)
    d.fill(None, odd=True)  # core answered, but with something that cannot be drawn
    assert dot() == window.AMBER and d.status.cget("text") == window.NOT_UNDERSTOOD
    d.fill({**SAMPLE, "core": {"halted": True, "uptime_s": 1}})
    assert dot() == window.RED
    d.loading()
    assert dot() == window.GREY
    chat.close()


def words_on(canvas):
    return [canvas.itemcget(i, "text") for i in canvas.find_all() if canvas.type(i) == "text"]


async def test_home_greets_and_shows_what_is_next_and_a_few_figures(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(Chat, "show_dash", lambda *_: None)  # core's own answer must not land in between
    chat = Chat(root, FakeCore())
    home = chat.dash.home
    assert window.ttk.Style(root).theme_use() == "clam"  # the native theme would ignore the table colours
    assert str(root.cget("bg")) == hud.BG and root.title() == "AHMAD"
    assert [chat.tabs.tab(t, "text") for t in chat.tabs.tabs()] == ["Home", "Chat"]
    assert home.state["words"] == window.WAITING  # no verdict before the first answer
    chat.dash.fill(SAMPLE)
    home.delete("all")
    home.paint(1280, 720)  # the hidden test window is too narrow for whole words
    words = words_on(home)
    assert home.state["colour"] == hud.AMBER
    assert window.waiting_words(SAMPLE["approvals"]) in words
    assert "call mum" in words and "Talk to Ahmad" in words
    assert [card[0] for card in home.state["cards"]] == [
        "Your okay",
        "Videos today",
        "Last 24 hours",
        "Connections",
    ]
    assert home.state["cards"][1][1:3] == ("1", "2 failed in total")
    chat.dash.fill({**SAMPLE, "core": {"halted": True, "uptime_s": 1}})
    assert home.state["colour"] == hud.RED and "carry on" in home.state["words"]
    chat.dash.fill(None)  # nothing known: no old figures
    assert {card[1] for card in home.state["cards"]} == {"-"} and home.state["rows"] == []
    home.on_talk()
    assert chat.tabs.select() == str(chat.chat_tab)
    w, h = chat.root.minsize()
    assert 0 < w <= root.winfo_screenwidth() and 0 < h <= root.winfo_screenheight()  # fits this screen
    chat.close()


def test_the_greeting_follows_the_clock():
    said = [window.greeting(h) for h in (4, 5, 11, 12, 17, 18, 23)]
    assert said == [f"Good {t}." for t in ("evening", *["morning"] * 2, *["afternoon"] * 2, *["evening"] * 2)]


def test_every_size_follows_the_scaling_of_the_display(tk_root):
    def sizes():
        page, menu = hud.Page(top), hud.Menu(top, "Ahmad", None)
        title = hud.Panel(top, "Videos").winfo_children()[0]
        return int(page.cget("width")), int(menu.cget("width")), title.pack_info()["padx"]

    top = tk.Toplevel(tk_root)
    was = sizes()
    try:
        hud.rescale(1.5)
        assert sizes() == tuple(n * 1.5 for n in was) and (hud.EDGE, hud.LEFT) == (27, 279)
    finally:
        hud.rescale(1)
        top.destroy()


def test_a_missing_painting_leaves_a_plain_page(tk_root, monkeypatch, tmp_path):
    monkeypatch.setattr(hud, "PAINTING", tmp_path / "none.jpg")
    hud.scene.cache_clear()
    picture = hud.piece(tk_root, (400, 300), panes=[(10, 10, 200, 100)])
    assert (picture.width(), picture.height()) == (400, 300)
    assert picture.get(390, 290) == (7, 13, 28)  # hud.BG
    hud.scene.cache_clear()
    monkeypatch.undo()
    assert hud.piece(tk_root, (400, 300)).get(200, 100) != (7, 13, 28)  # and the real one is there


def test_the_menu_items_stay_apart_in_a_low_window(tk_root):
    top = tk.Toplevel(tk_root)
    menu = hud.Menu(top, "Ahmad", lambda key: None)
    menu.place(x=0, y=0, width=150, height=350)
    top.geometry("400x390")
    menu.show([(str(i), f"Page {i}") for i in range(8)], ("full", "Full screen"), "0")
    top.update()
    spots = menu.spots()
    assert all(b - a >= menu.step() for (a, *_), (b, *_) in zip(spots, spots[1:], strict=False))
    assert [menu.under(y + 3) for y, *_ in spots] == [key for _, key, _ in spots]
    top.destroy()


async def test_the_menu_picks_pages_by_mouse_and_keyboard(root, monkeypatch):
    monkeypatch.setattr(Chat, "summon", lambda self: None)
    chat = await opened(root, monkeypatch)
    answer(chat, waiting(0))
    menu = chat.menu
    assert [label for _, label in menu.items] == ["Home", "Chat", "Ahmad", "Reminders", "Videos", "Details"]
    spots = {label: top for top, _, label in menu.spots()}
    for label, page in (
        ("Chat", chat.chat_tab),
        ("Ahmad", chat.about),
        ("Details", chat.dash.details),
        ("Home", chat.dash_tab),
    ):
        menu.click(types.SimpleNamespace(y=spots[label] + 5))
        root.update()
        assert chat.tabs.select() == str(page) == menu.chosen, label
    menu.move_to(1)
    menu.on_pick(menu.items[menu.at][0])  # what Return does
    assert chat.tabs.select() == str(chat.chat_tab)
    chat.pick("reminders")
    root.update()
    assert chat.tabs.select() == str(chat.listing) and not menu.winfo_manager()  # it fills the window
    chat.close_tab(chat.listing)
    root.update()
    assert menu.winfo_manager() == "place"
    answer(chat, waiting(1))
    assert menu.items[-1][1] == "Your okay"  # a page that came up by itself is listed too
    assert {"<Key-Up>", "<Key-Down>", "<Key-Return>"} <= set(menu.bind())
    chat.close()


def test_a_panel_is_a_title_and_a_body_inside_a_faint_edge(tk_root):
    panel = hud.Panel(tk_root, "Videos")
    assert int(panel.cget("highlightthickness")) == 1
    (title, body) = panel.winfo_children()
    assert title.cget("text") == "Videos" and body is panel.body
    assert len(hud.Panel(tk_root).winfo_children()) == 1  # no title, no title label
    panel.destroy()


async def test_the_tabs_and_tables_can_be_reached_from_the_keyboard(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(Chat, "refresh_dash", lambda self: None)  # an answer could open a page
    chat = Chat(root, FakeCore())
    root.update()
    chat.tabs.select(chat.chat_tab)
    root.update()
    assert str(root.focus_lastfor()) == str(chat.entry)  # the Chat tab puts the typing focus in the entry
    chat.tabs.select(chat.dash_tab)
    assert "<Control-Key-Tab>" in root.bind() and "<Control-Shift-Key-Tab>" in root.bind()
    assert chat.menu.cget("takefocus") in ("1", 1)  # the menu stands in for the notebook's own tabs
    chat.tabs.select(chat.dash_tab)
    cycle = lambda widget, step: root.tk.eval(f"catch {{ttk::notebook::TLCycleTab {widget} {step}}}")  # noqa: E731
    cycle(chat.entry, 1)  # what Ctrl+Tab does, from the entry
    assert chat.tabs.index("current") == 1
    cycle(chat.dash.videos, -1)  # and Ctrl+Shift+Tab, from a table
    assert chat.tabs.index("current") == 0
    style = window.ttk.Style(root)
    focused = {
        opt: dict(style.map("HUD.Treeview", opt)) for opt in ("bordercolor", "lightcolor", "darkcolor")
    }
    assert all(m["focus"] == hud.ACCENT for m in focused.values())  # a table with the focus has a accent edge
    assert chat.dash.videos.cget("takefocus") in ("", "ttk::takefocus")  # a table takes the focus by default
    # the transcript can be reached by Tab, and shows a accent edge while it has the focus, as a table does
    assert chat.log.cget("takefocus") in ("1", 1, True) and str(chat.log.cget("highlightcolor")) == hud.ACCENT
    assert (
        str(chat.log.cget("highlightbackground")) == hud.PANEL
        and int(chat.log.cget("highlightthickness")) == 1
    )
    page = chat.entry.master.master  # Tab follows stacking order; this window is not on screen to ask Tk
    assert page.winfo_children()[0] is chat.entry.master and chat.log.master.master in page.winfo_children()
    assert chat.entry.bind("<Return>")  # Enter in the entry is still the window's own send handler
    assert "<Key-Return>" not in root.bind()  # and tab traversal did not claim Enter at the top level
    chat.close()


async def test_shift_tab_leaves_the_transcript_for_the_entry(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(Chat, "refresh_dash", lambda self: None)  # an answer could open a page
    chat = Chat(root, FakeCore())
    chat.tabs.select(chat.chat_tab)
    root.update()
    assert chat.log.bind("<Shift-Tab>")  # Tk's Text class would end it with a bare break, focus unmoved
    chat.log.focus_set()
    # Tcl could not load its own command for this (seen on a CI machine): the window must not need it
    monkeypatch.setattr(tk.Misc, "tk_focusPrev", lambda self: pytest.fail("not needed"))
    assert chat.leave_log_backwards(None) == "break"  # and the event goes no further
    assert str(root.focus_lastfor()) == str(chat.entry)  # the entry comes just before the transcript
    chat.close()


async def test_a_show_that_arrives_while_a_request_is_out_asks_again_when_it_lands(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    core = FakeCore(silent=True)  # holds each request until the core is closed
    chat = Chat(root, core)
    chat.refresh_dash()
    await until(root, lambda: core.asked == 1, "the first request")
    chat.open_dash()  # core said "show the dashboard"; the request already out may be older than that
    assert core.asked == 1 and chat.dash_again
    asyncio.run_coroutine_threadsafe(core.close(), chat.loop).result(5)  # the first answer lands
    await until(root, lambda: core.asked == 2, "a second request after the first landed")
    await settle(root, 0.3)
    assert core.asked == 2 and not chat.dash_again  # once, not on every answer
    chat.close()


async def test_the_selected_tab_is_the_one_shown_after_every_switch(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    monkeypatch.setattr(Chat, "refresh_dash", lambda self: None)  # no answer of its own in between
    chat = Chat(root, FakeCore())
    for n in (1, 0, 1, 0):
        chat.tabs.select(n)
        root.update()
        assert chat.tabs.index("current") == n and chat.tabs.select() == chat.tabs.tabs()[n]
        assert chat.menu.chosen == chat.tabs.select()
    chat.close()


async def test_the_only_timers_are_the_pump_and_the_tick(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)

    def timers():
        return set(root.tk.splitlist(root.tk.call("after", "info")))

    before = timers()
    chat = Chat(root, FakeCore())
    await settle(root, 0.4)
    assert timers() - before == {chat.pump_id, chat.tick_id}  # nothing moves by itself
    chat.close()
    assert timers() - before == set()  # and a closed window leaves none behind


async def test_core_asking_to_show_the_dashboard_opens_it_quietly(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    core, rang = FakeCore(), []
    chat = Chat(root, core)
    root.bell = lambda *a, **k: rang.append(1)
    await until(root, lambda: chat.dash.status.cget("text") == "Running", "the first answer")
    chat.tabs.select(chat.chat_tab)
    root.iconify()
    root.update()
    assert root.state() == "iconic" and chat.tabs.index("current") == 1
    core.on_show("settings")  # a part of the window it does not know: ignored, not even a note
    chat.pump()
    assert root.state() == "iconic" and chat.tabs.index("current") == 1 and not rang
    assert "settings" not in transcript(chat)
    core.on_show("dashboard")
    chat.pump()
    assert (
        chat.tabs.index("current") == 0 and root.state() == "normal"
    )  # up, from minimized, on the dashboard
    assert not rang  # raised without the bell
    await until(root, lambda: core.asked >= 1, "the dashboard asked for at once")
    await until(root, lambda: chat.dash.status.cget("text") == "Running", "the dashboard filled")
    chat.inbox.put(("alert", "call mum"))
    chat.pump()
    assert chat.tabs.select() == str(chat.message) and rang == [1]  # an alert: its tab, and the bell
    chat.close()


async def test_asking_for_the_dashboard_when_it_is_already_selected_still_refreshes_it(root, monkeypatch):
    monkeypatch.setattr(window, "RETRY", 60)
    core = FakeCore()
    chat = Chat(root, core)
    chat.tabs.select(chat.dash_tab)
    await until(root, lambda: chat.dash.status.cget("text") == "Running", "the first fill")
    seen = core.asked
    core.on_show("dashboard")  # no tab change happens now, so the refresh must not wait for one
    chat.pump()
    await until(root, lambda: core.asked > seen, "a refresh at once")
    chat.close()


def waiting(n, urgent=0):
    return {**SAMPLE, "approvals": {"waiting": n, "urgent": urgent, "oldest_s": 1 if n else None}}


def answer(chat, data):
    chat.inbox.put(("dash", data))
    chat.pump()


async def opened(root, monkeypatch):
    """A window whose own requests stay unanswered, so only the answers a test hands it count."""
    monkeypatch.setattr(window, "RETRY", 60)
    chat = Chat(root, FakeCore(silent=True))
    await settle(root, 0.3)
    return chat


async def test_your_okay_follows_the_approvals_and_stays_closed_until_more_wait(root, monkeypatch):
    chat = await opened(root, monkeypatch)
    answer(chat, waiting(2, 1))
    assert chat.tabs.select() == str(chat.okay)
    assert chat.okay.shown["title"] == "2 things need your okay. One is urgent."
    chat.tabs.select(chat.chat_tab)
    answer(chat, waiting(2, 1))
    assert chat.tabs.select() == str(chat.chat_tab)  # the same news does not take the screen again
    chat.close_buttons[str(chat.okay)].invoke()
    for data in (waiting(2), None, waiting(2)):  # an outage does not make the same two new
        answer(chat, data)
        assert not chat.is_open(chat.okay)
    answer(chat, waiting(1))
    answer(chat, waiting(2))
    assert chat.is_open(chat.okay)  # something new
    answer(chat, waiting(0))
    assert not chat.is_open(chat.okay)  # closes by itself
    chat.close()


async def test_stopped_opens_for_each_new_outage_and_closes_when_it_is_over(root, monkeypatch):
    chat = await opened(root, monkeypatch)
    halted = {**waiting(0), "core": {"halted": True, "uptime_s": 1}}
    answer(chat, halted)
    assert chat.tabs.select() == str(chat.stopped)
    assert chat.stopped.shown["title"] == "Halted. Say 'carry on' to resume."
    chat.close_current()  # what Ctrl+W does
    answer(chat, halted)
    assert not chat.is_open(chat.stopped)
    answer(chat, None)  # a different outage
    assert chat.stopped.shown["title"] == "Ahmad's background service is not reachable"
    answer(chat, waiting(0))
    assert not chat.is_open(chat.stopped) and chat.tabs.select() == str(chat.dash_tab)
    answer(chat, {"core": {}})
    assert chat.stopped.shown["title"] == window.NOT_UNDERSTOOD
    chat.close()


async def test_a_video_tab_opens_only_for_news_and_opens_only_https(root, monkeypatch):
    chat = await opened(root, monkeypatch)
    answer(chat, waiting(0))
    assert not chat.is_open(chat.video)  # nothing old at start
    new = {"id": 8, "state": "uploaded", "title": "Owls", "link": "https://youtu.be/x", "at": "?"}
    bad = {"id": 9, "state": "failed", "title": "Bees", "link": "http://no", "at": "?"}
    answer(chat, {**waiting(0), "videos": {**SAMPLE["videos"], "recent": [bad, new]}})
    assert chat.tabs.select() == str(chat.video) and [link for _, link, _ in chat.films] == ["", new["link"]]
    clicked = []
    monkeypatch.setattr(window.webbrowser, "open", clicked.append)
    (button,) = [w for w in chat.film_box.winfo_children() if isinstance(w, tk.Button)]
    button.invoke()
    assert clicked == [new["link"]]
    chat.close_tab(chat.video)
    answer(chat, {**waiting(0), "videos": {**SAMPLE["videos"], "recent": [bad, new]}})
    assert not chat.is_open(chat.video) and not chat.films
    chat.close()


async def test_a_new_tab_does_not_take_the_screen_from_someone_typing(root, monkeypatch):
    chat = await opened(root, monkeypatch)
    chat.tabs.select(chat.chat_tab)
    root.update()
    chat.entry.insert(0, "half a line")
    answer(chat, waiting(1))
    assert chat.tabs.select() == str(chat.chat_tab) and chat.entry.get() == "half a line"
    assert chat.tabs.tab(chat.okay, "text") == f"{window.ON} Your okay"
    assert str(root.focus_lastfor()) == str(chat.entry)
    chat.tabs.select(chat.okay)
    root.update()
    assert chat.tabs.tab(chat.okay, "text") == "Your okay"
    chat.close()


async def test_a_new_tab_does_not_pull_the_owner_out_of_a_chat(root, monkeypatch):
    """Ahmad asks for an okay in the chat: the owner is about to type the answer there."""
    looking = [True]
    monkeypatch.setattr(Chat, "focused", lambda self: looking[0])
    chat = await opened(root, monkeypatch)
    chat.tabs.select(chat.chat_tab)
    root.update()
    answer(chat, waiting(1))
    assert chat.tabs.select() == str(chat.chat_tab) and chat.is_open(chat.okay)
    looking[0] = False  # the owner is in another program: now the tab may come forward
    answer(chat, waiting(2))
    assert chat.tabs.select() == str(chat.okay)
    chat.close()


async def test_a_message_closes_only_after_it_has_been_seen(root, monkeypatch):
    monkeypatch.setattr(window, "SEEN_FOR", 0.3)
    monkeypatch.setattr(Chat, "summon", lambda self: None)
    looking = [False]
    monkeypatch.setattr(Chat, "focused", lambda self: looking[0])
    chat = await opened(root, monkeypatch)
    chat.tabs.select(chat.chat_tab)
    root.update()
    chat.inbox.put(("alert", "call mum"))
    await settle(root, 0.6)
    assert chat.is_open(chat.message)  # in front, but the window is not the focused one
    looking[0] = True
    await until(root, lambda: not chat.is_open(chat.message), "closed once seen")
    assert chat.tabs.select() == str(chat.chat_tab) and "call mum" in transcript(chat)
    chat.close()


async def test_details_opens_by_key_and_permanent_tabs_cannot_be_closed(root, monkeypatch):
    chat = await opened(root, monkeypatch)
    chat.pick(str(chat.dash.details))
    assert chat.tabs.select() == str(chat.dash.details)
    chat.close_buttons[str(chat.dash.details)].invoke()
    assert not chat.is_open(chat.dash.details) and chat.tabs.select() == str(chat.dash_tab)
    assert {"<Key-F2>", "<Key-Escape>", "<Control-Key-w>"} <= set(root.bind())
    for page in (chat.dash_tab, chat.chat_tab):
        chat.close_tab(page)
        assert chat.is_open(page)
    chat.close()


async def test_an_outage_does_not_lose_approvals_that_still_wait(root, monkeypatch):
    chat = await opened(root, monkeypatch)
    for data in (waiting(2), None, waiting(2)):
        answer(chat, data)
    assert chat.is_open(chat.okay)
    chat.close()


async def test_a_second_alert_shows_its_text_or_is_marked_while_typing(root, monkeypatch):
    monkeypatch.setattr(Chat, "summon", lambda self: None)
    chat = await opened(root, monkeypatch)

    def alert(text):
        chat.inbox.put(("alert", text))
        chat.pump()

    alert("one")
    chat.tabs.select(chat.dash_tab)
    alert("two")
    assert chat.tabs.select() == str(chat.message)
    chat.tabs.select(chat.chat_tab)
    root.update()
    chat.entry.insert(0, "a draft")
    alert("three")
    assert chat.tabs.select() == str(chat.chat_tab)
    assert chat.tabs.tab(chat.message, "text") == f"{window.ON} Message"
    chat.close()


# --- full screen, and the pages asked for -------------------------------------------------------


async def test_full_screen_goes_on_and_off_by_its_control_f11_and_escape(root, monkeypatch):
    chat = await opened(root, monkeypatch)
    set_to = []
    monkeypatch.setattr(root, "attributes", lambda *a: set_to.append(a[1]) if a[0] == "-fullscreen" else None)
    chat.pick("full")
    assert set_to == [True] and chat.menu.last[1] == "Exit full screen"
    chat.open_details()
    chat.back()  # Escape closes a page that can be closed first
    assert set_to == [True] and not chat.is_open(chat.dash.details)
    chat.back()
    assert set_to == [True, False] and chat.menu.last[1] == "Full screen"
    assert "<Key-F11>" in root.bind()
    chat.close()


async def test_asking_for_a_page_puts_it_in_front(root, monkeypatch):
    monkeypatch.setattr(Chat, "summon", lambda self: None)
    chat = await opened(root, monkeypatch)
    answer(chat, waiting(0))
    for what, page in (
        ("chat", chat.chat_tab),
        ("details", chat.dash.details),
        ("ahmad", chat.about),
        ("reminders", chat.listing),
        ("dashboard", chat.dash_tab),
        ("videos", chat.listing),
    ):
        chat.core.on_show(what)
        chat.pump()
        assert chat.tabs.select() == str(page), what
    assert [row[:2] for row in chat.listing.shown["rows"]] == [("Cats", "Uploaded"), ("Dogs", "Failed")]
    chat.last, chat.reached = None, False  # core has not answered yet
    chat.show_page("reminders")
    assert chat.listing.shown["lines"] == [window.WAITING] and not chat.listing.shown["rows"]
    chat.reached = True  # he was tried and did not answer: that is not "no reminders"
    chat.show_page("reminders")
    assert "not reachable" in chat.listing.shown["lines"][0]
    chat.last = {**SAMPLE, "reminders": []}
    chat.show_page("reminders")
    assert chat.listing.shown["lines"] == ["Nothing to show yet."]
    chat.close()


async def test_the_ahmad_page_shows_what_he_does_unasked_and_closes(root, monkeypatch):
    chat = await opened(root, monkeypatch)
    assert chat.about.shown["title"] == window.WAITING
    habits = {"brief": True, "checkin": True, "plan": False, "warnings": True, "video": False, "dim": True}
    answer(chat, {**waiting(0), "ahmad": {"habits": habits, "lessons": 3}})
    chat.pick(str(chat.about))
    assert chat.about.shown["title"] == "Ahmad is running"
    assert [r[1] for r in chat.about.shown["rows"]] == ["On", "On", "Off", "On", "Off", "On", "3"]
    for data in (waiting(0), None):  # a core from before this page, and none at all: nothing is made up
        answer(chat, data)
        assert {r[1] for r in chat.about.shown["rows"]} == {"-"}
    chat.tabs.select(chat.about)
    chat.back()
    assert not chat.is_open(chat.about)
    chat.close()


async def test_a_list_closes_by_itself_and_the_page_before_it_is_back(root, monkeypatch):
    monkeypatch.setattr(Chat, "summon", lambda self: None)
    monkeypatch.setattr(Chat, "focused", lambda self: False)  # in the tray, or behind another program
    chat = await opened(root, monkeypatch)
    answer(chat, SAMPLE)
    chat.open_details()
    root.update()
    chat.show_page("reminders")
    root.update()
    assert chat.tabs.select() == str(chat.listing) and not chat.menu.winfo_manager()
    assert chat.listing.shown["rows"][0][0] == "call mum" and not chat.listing.shown["lines"]
    chat.listed_at -= window.SEEN_FOR + 1
    chat.show_page("reminders")  # asked for again while it is in front: its time starts again
    chat.age_tabs()
    assert chat.is_open(chat.listing)
    monkeypatch.setattr(window, "SEEN_FOR", 0.3)  # only now: a busy computer draws slowly
    await until(root, lambda: not chat.is_open(chat.listing), "closed, though nobody looked")
    assert chat.tabs.select() == str(chat.dash.details) and chat.menu.winfo_manager() == "place"
    chat.close()


@pytest.mark.parametrize("size", [(360, 340), (1280, 720)])
def test_a_stage_keeps_any_text_on_the_page(root, size):
    stage = hud.Stage(root)
    stage.winfo_width, stage.winfo_height = (lambda: size[0]), (lambda: size[1])
    lines = ["word " * 60] * 6
    stage.show(
        title="A long answer. " * 20,
        lines=lines,
        rows=[("left " * 40, "right", hud.ACCENT)],
    )
    stage.redraw()
    x1, y1, x2, y2 = stage.bbox("words")
    assert x1 >= 0 and y1 >= 0 and x2 <= size[0] and y2 <= size[1]
    stage.show(title="Many.", lines=["Buy some milk."] * 80, rows=[])
    stage.redraw()
    x1, y1, x2, y2 = stage.bbox("words")
    assert y1 >= 0 and y2 <= size[1]
    stage.destroy()


def test_closing_hides_the_window_only_behind_an_icon_and_a_second_start_only_wakes_it(monkeypatch):
    done, running = [], [False]
    root = types.SimpleNamespace(
        iconbitmap=lambda default: None,
        protocol=lambda _name, close: done.append(close),
        withdraw=lambda: done.append("hidden"),
        iconify=lambda: done.append("on the taskbar"),
        mainloop=lambda: None,
    )
    inbox = []
    chat = types.SimpleNamespace(full_screen=lambda on: None, inbox=types.SimpleNamespace(put=inbox.append))
    icon = types.SimpleNamespace(shown=True, stop=lambda: done.append("icon gone"))
    monkeypatch.setattr(window.tk, "Tk", lambda: root)
    monkeypatch.setattr(window, "Chat", lambda r: chat)
    monkeypatch.setattr(window.tray, "wake", lambda: running[0])
    monkeypatch.setattr(window.tray, "Tray", lambda tip, pick: pick("open") or icon)
    monkeypatch.setattr(window.ctypes, "WinDLL", lambda *a, **kw: types.SimpleNamespace(CreateMutexW=print))
    monkeypatch.setattr(window.ctypes, "get_last_error", lambda: 0)
    window.main()
    close = done[0]
    assert inbox == [("tray", "open")] and done[1:] == ["icon gone"]
    close()
    icon.shown = False
    close()
    assert done[2:] == ["hidden", "on the taskbar"]
    monkeypatch.setattr(window.ctypes, "get_last_error", lambda: 183)  # one that is still starting
    window.main()
    monkeypatch.setattr(window.ctypes, "get_last_error", lambda: 0)
    running[0] = True
    window.main()
    assert len(done) == 4


async def test_two_answers_at_once_keep_their_own_paragraphs(root, monkeypatch):
    chat = await opened(root, monkeypatch)
    first, second = object(), object()
    said = [
        (first, "One."),
        (first, "Two."),
        (second, "Other."),
        (first, "Three."),
        "Reminder.",
        (first, "Four."),
    ]
    for text in said:
        chat.inbox.put(("alert" if isinstance(text, str) else "say", text))
    chat.pump()
    lines = [x.partition("ahmad: ")[2] for x in transcript(chat).splitlines() if x.startswith("ahmad: ")]
    assert lines[-5:] == ["One. Two.", "Other.", "Three.", "Reminder.", "Four."]
    chat.close()
