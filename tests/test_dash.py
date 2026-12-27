"""The dashboard snapshot: what it counts, what it leaves out, and that the pipe hands it to the owner."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

from pydantic import SecretStr

from ahmad import skills
from ahmad.assistant import Assistant
from ahmad.core import dash, pipes, store, win32
from ahmad.core.store import audit, now, set_state
from ahmad.server import Server

HOUR = timedelta(hours=1)
LINKS = ("telegram", "calendar", "youtube", "ringer", "nvidia")


def snap(conn, s, started=None):
    return dash.snapshot(conn, s, started or datetime.now(UTC))


def approval(conn, *, created=None, expires=None, decided=None, urgent=0, action="a", reason="r"):
    conn.execute(
        "INSERT INTO approvals(kind, action, reason, created, expires, decided, urgent)"
        " VALUES (?,?,?,?,?,?,?)",
        ("k", action, reason, created or now(), expires or now(HOUR), decided, urgent),
    )


def video(conn, state, *, created=None, uploaded=None, title="", youtube_id="", description=""):
    conn.execute(
        "INSERT INTO videos(created, angle, state, title, description, youtube, uploaded)"
        " VALUES (?,0,?,?,?,?,?)",
        (created or now(), state, title, description, youtube_id, uploaded),
    )


def test_empty_database_has_every_key_with_zeros_and_empties(settings, conn):
    d = snap(conn, settings)
    assert d.keys() == {"at", "core", "ahmad", "links", "approvals", "reminders", "videos", "activity"}
    assert d["core"] == {"halted": False, "uptime_s": 0}
    assert d["ahmad"] == {"habits": dict.fromkeys(skills._SWITCHES, True), "lessons": 0}
    assert d["links"] == {
        "telegram": False,
        "calendar": False,
        "youtube": False,
        "ringer": False,
        "nvidia": True,
    }
    assert d["approvals"] == {"waiting": 0, "urgent": 0, "oldest_s": None}
    assert d["reminders"] == []
    assert d["videos"] == {
        "configured": False,
        "privacy": "private",
        "today": 0,
        "counts": {"making": 0, "rendered": 0, "uploaded": 0, "failed": 0},
        "posts": {},
        "recent": [],
    }
    assert d["activity"] == {"day": {"total": 0, "refused": 0, "failed": 0}, "recent": []}
    json.dumps(d)  # plain data all the way down


def test_core_state_and_uptime(settings, conn):
    set_state(conn, "halt", "1")
    d = snap(conn, settings, datetime.now(UTC) - timedelta(seconds=90))
    assert d["core"]["halted"] is True
    assert 90 <= d["core"]["uptime_s"] < 95
    assert d["at"] <= now()


def test_approvals_count_only_the_waiting_ones(settings, conn):
    approval(conn, created=now(-3 * HOUR), expires=now(HOUR), urgent=1)  # waiting, the oldest
    approval(conn, created=now(-HOUR), expires=now(HOUR))  # waiting
    approval(conn, created=now(-5 * HOUR), expires=now(-HOUR), urgent=1)  # expired, never answered
    approval(conn, created=now(-4 * HOUR), expires=now(HOUR), decided=now(), urgent=1)  # decided
    a = snap(conn, settings)["approvals"]
    assert (a["waiting"], a["urgent"]) == (2, 1)
    assert 3 * 3600 <= a["oldest_s"] < 3 * 3600 + 5


def test_reminders_are_the_next_five_undone_ones_by_due_time(settings, conn):
    for n in (6, 2, 4, 1, 7, 3, 5):  # out of order on purpose
        conn.execute(
            "INSERT INTO reminders(due, text, created) VALUES (?,?,?)", (now(n * HOUR), f"r{n}", now())
        )
    conn.execute(
        "INSERT INTO reminders(due, text, created, delivered) VALUES (?,'done',?,?)", (now(), now(), now())
    )
    conn.execute(
        "INSERT INTO reminders(due, text, created, cancelled) VALUES (?,'cancelled',?,?)",
        (now(), now(), now()),
    )
    got = snap(conn, settings)["reminders"]
    assert [r["text"] for r in got] == ["r1", "r2", "r3", "r4", "r5"]
    assert all(r.keys() == {"due", "text", "repeat"} for r in got)
    for n in (8, 9):
        conn.execute(
            "INSERT INTO reminders(due, text, created) VALUES (?,?,?)",
            (now(n * HOUR), f"Your {n} hour timer is done.", now()),
        )
    got = snap(conn, settings)["reminders"]
    assert [r["text"] for r in got] == ["r1", "r2", "r3", "r4", "r5", "Your 8 hour timer is done."]
    assert got == sorted(got, key=lambda r: r["due"])


def test_videos_counts_links_and_the_daily_number(settings, conn):
    s = settings.model_copy(update={"youtube_privacy": "Unlisted"})
    video(conn, "failed", title="old failure")  # id 1: pushed out of the last six by the rest
    video(conn, "making")
    video(conn, "uploading", title="mid-upload", youtube_id="NOTLINKED1")
    video(conn, "rendered", title="ready")
    video(conn, "uploaded", title="today", youtube_id="abcDEF12345", uploaded=now())
    video(conn, "uploaded", title="last week", youtube_id="zzzZZZ99999", uploaded=now(-7 * 24 * HOUR))
    video(conn, "failed", title="broke", youtube_id="NOTLINKED2")
    v = snap(conn, s)["videos"]
    assert v["counts"] == {"making": 2, "rendered": 1, "uploaded": 2, "failed": 2}
    assert (v["today"], v["privacy"]) == (1, "unlisted")
    assert [r["id"] for r in v["recent"]] == [7, 6, 5, 4, 3, 2]  # newest first, six of them
    by_title = {r["title"]: r for r in v["recent"]}
    assert by_title["today"]["link"] == "https://youtu.be/abcDEF12345"
    assert by_title["last week"]["link"] == "https://youtu.be/zzzZZZ99999"
    assert [r["link"] for r in v["recent"] if r["state"] != "uploaded"] == ["", "", "", ""]
    assert by_title["today"]["at"] >= now(-HOUR)  # uploaded time when there is one
    assert by_title["ready"]["at"] >= now(-HOUR)  # created time otherwise
    assert all(r.keys() == {"id", "state", "title", "link", "at"} for r in v["recent"])


def test_activity_counts_the_last_day_and_lists_the_last_twelve(settings, conn):
    conn.execute(  # older than a day: neither counted nor listed
        "INSERT INTO audit(ts, actor, kind, level, decision, detail) VALUES (?,?,?,?,?,?)",
        (now(-2 * 24 * HOUR), "core", "old.one", 1, "refused", "{}"),
    )
    audit(conn, "core", "x.y", "refused", 1, note="MARKER-123")
    audit(conn, "owner", "x.z", "failed", 1)
    audit(conn, "claude", "x.ok", "done", 0)
    for i in range(12):
        audit(conn, "core", f"n.{i}", "done", 0)
    a = snap(conn, settings)["activity"]
    assert a["day"] == {"total": 15, "refused": 1, "failed": 1}
    assert [r["kind"] for r in a["recent"]] == [f"n.{i}" for i in range(11, -1, -1)]
    assert all(r.keys() == {"ts", "actor", "kind", "decision"} for r in a["recent"])
    assert "MARKER-123" not in json.dumps(snap(conn, settings))


async def test_what_he_does_unasked_follows_the_switches(settings, conn, brains):
    a = Assistant(settings, conn, brains)
    _ = [x async for x in a.hear("turn off the weekly plan", True)]
    set_state(conn, "computer.lessons", json.dumps(["LESSON-MARKER one", "two"]))
    d = snap(conn, settings)["ahmad"]
    assert d["lessons"] == 2 and [k for k, on in d["habits"].items() if not on] == ["plan"]
    assert "MARKER" not in json.dumps(d)  # how many, never what


def test_nothing_private_leaves_the_snapshot(settings, conn):
    s = settings.model_copy(
        update={
            "telegram_bot_token": SecretStr("123456:" + "a" * 30),
            "telegram_owner_chat_id": "424242",
            "youtube_client_id": "ID-MARKER",
            "youtube_client_secret": SecretStr("SECRET-MARKER"),
            "youtube_refresh_token": SecretStr("REFRESH-MARKER"),
        }
    )
    audit(conn, "core", "x.y", "refused", 1, note="MARKER-123")
    approval(conn, action="ACTION-MARKER", reason="REASON-MARKER", urgent=1)
    video(conn, "uploaded", title="Fine title", description="DESC-MARKER", youtube_id="abcDEF12345")
    text = json.dumps(snap(conn, s))
    for marker in ("MARKER", "nvapi", "424242", "a" * 30, "SECRET-test"):
        assert marker not in text
    assert "Fine title" in text  # the owner's own titles are shown


def test_links_follow_the_settings(settings, conn):
    def links(s):
        return snap(conn, s)["links"]

    off = settings.model_copy(update={"nvidia_api_key": None})
    assert links(off) == dict.fromkeys(LINKS, False)
    on = {
        "telegram": {"telegram_bot_token": SecretStr("123456:" + "a" * 30), "telegram_owner_chat_id": "42"},
        "calendar": {
            "google_calendar_client_id": "id",
            "google_calendar_client_secret": SecretStr("secret"),
            "google_calendar_refresh_token": SecretStr("refresh"),
        },
        "youtube": {
            "youtube_client_id": "id",
            "youtube_client_secret": SecretStr("secret"),
            "youtube_refresh_token": SecretStr("refresh"),
        },
        "nvidia": {"nvidia_api_key": SecretStr("nvapi-x")},
    }
    for name, update in on.items():
        assert links(off.model_copy(update=update)) == {k: k == name for k in LINKS}
    ringer = {
        "telegram_ringer_api_id": 12345,
        "telegram_ringer_api_hash": SecretStr("hash"),
        "telegram_ringer_session": SecretStr("session"),
        "telegram_ringer_owner_access": 99,
        "telegram_owner_chat_id": "42",
    }
    assert links(off.model_copy(update=ringer))["ringer"] is True


async def _ask(r, w, msg):
    w.write(json.dumps(msg).encode() + b"\n")
    await w.drain()
    return json.loads(await asyncio.wait_for(r.readline(), 5))


async def test_the_owner_gets_a_snapshot_over_the_pipe(settings, conn, brains):
    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=win32.current_sid())
    async with await srv.start():
        r, w = await pipes.connect(settings.ahmad_pipe, limit=64 * 1024)
        got = await _ask(r, w, {"type": "dash", "id": 7})
        assert got.keys() == {"type", "id", "data"}
        assert (got["type"], got["id"]) == ("dash", 7)
        assert got["data"].keys() == {
            "at",
            "core",
            "ahmad",
            "links",
            "approvals",
            "reminders",
            "videos",
            "activity",
        }
        assert got["data"]["core"]["uptime_s"] >= 0 and got["data"]["core"]["working"] is False
        async with srv.a.computer.lock:  # he is working the laptop
            assert (await _ask(r, w, {"type": "dash", "id": 8}))["data"]["core"]["working"] is True
        # any kind of id comes back as it came; the loop carries on and the poll leaves no audit row
        got = await _ask(r, w, {"type": "dash", "id": {"n": [1]}})
        assert got["id"] == {"n": [1]}
        got = await _ask(r, w, {"type": "dash"})
        assert got["id"] is None
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0
        w.close()


def test_posts_are_counted_for_the_platforms_switched_on_only(conn, settings):
    s = settings.model_copy(update={"crosspost_to": "facebook, tiktok"})
    conn.execute(
        "INSERT INTO posts(video, platform, state) VALUES (1,'facebook','posted'),(1,'tiktok','posting')"
    )
    conn.execute(
        "INSERT INTO posts(video, platform, state) VALUES (2,'tiktok','failed'),(2,'instagram','posted')"
    )
    assert snap(conn, s)["videos"]["posts"] == {
        "facebook": {"waiting": 0, "posted": 1, "failed": 0},
        "tiktok": {"waiting": 1, "posted": 0, "failed": 1},
    }


def raw_audit(conn, decision, actor="core", kind="x.y"):
    conn.execute(
        "INSERT INTO audit(ts, actor, kind, level, decision, detail) VALUES (?,?,?,?,?,?)",
        (now(), actor, kind, 1, decision, "{}"),
    )


def test_every_kind_of_refusal_and_failure_is_counted_once(settings, conn):
    for decision in ("refused_unverified", "refused_halt", "refused_floored", "refused_L3", "refused"):
        raw_audit(conn, decision)
    for decision in ("failed", "ring failed"):
        raw_audit(conn, decision)
    for decision in ("done", "ran", "approved"):
        raw_audit(conn, decision)
    assert snap(conn, settings)["activity"]["day"] == {"total": 10, "refused": 5, "failed": 2}


def test_held_answers_are_not_reminders(settings, conn):
    srv = Server(settings, conn, Assistant(settings, conn, {}), owner_sid=win32.current_sid())
    srv.hold("a private answer")
    conn.execute(  # a held row whose two clock reads straddled a second boundary
        "INSERT INTO reminders(due, text, created) VALUES (?,?,?)", (now(-HOUR), "held late", now())
    )
    conn.execute("INSERT INTO reminders(due, text, created) VALUES (?,?,?)", (now(HOUR), "real", now()))
    assert [r["text"] for r in snap(conn, settings)["reminders"]] == ["real"]


def test_one_snapshot_stays_far_below_the_window_line_limit(settings, conn):
    s = settings.model_copy(update={"crosspost_to": "facebook"})
    for n in range(5):
        conn.execute(
            "INSERT INTO reminders(due, text, created) VALUES (?,?,?)",
            (now((n + 1) * HOUR), "\u00e9\u4e2d" * 2500, now()),
        )
    d = snap(conn, s)
    assert [len(r["text"]) for r in d["reminders"]] == [200] * 5
    assert len(json.dumps(d).encode()) < 16 * 1024
    # every free-text field at once, in characters that need a surrogate pair each when escaped
    big = "\U0001f600" * 5000
    for state in ("uploaded", "uploaded", "uploaded", big[:50], big[:50], big[:50]):
        video(conn, state, title=big, youtube_id=big)
    for _ in range(12):
        raw_audit(conn, big, actor=big, kind=big)
    d = snap(conn, s)
    assert {len(r["title"]) for r in d["videos"]["recent"]} == {120}
    assert {len(r["state"]) for r in d["videos"]["recent"]} == {8, 50}
    assert {len(r["link"]) for r in d["videos"]["recent"]} == {0, len("https://youtu.be/") + 60}
    assert {len(r["kind"]) for r in d["activity"]["recent"]} == {60}
    assert len(json.dumps(d).encode()) < 64 * 1024 - 8 * 1024


def test_a_post_state_it_does_not_know_is_counted_nowhere(conn, settings):
    s = settings.model_copy(update={"crosspost_to": "facebook"})
    conn.execute(
        "INSERT INTO posts(video, platform, state) VALUES (1,'facebook','weird'),(2,'facebook','posted')"
    )
    assert snap(conn, s)["videos"]["posts"] == {"facebook": {"waiting": 0, "posted": 1, "failed": 0}}


async def test_a_snapshot_that_raises_gets_no_data_and_the_connection_lives_on(
    settings, conn, brains, monkeypatch
):
    def broken(*_args):
        raise RuntimeError("boom")

    srv = Server(settings, conn, Assistant(settings, conn, brains), owner_sid=win32.current_sid())
    async with await srv.start():
        r, w = await pipes.connect(settings.ahmad_pipe, limit=64 * 1024)
        monkeypatch.setattr(dash, "snapshot", broken)
        assert await _ask(r, w, {"type": "dash", "id": 1}) == {"type": "dash", "id": 1, "data": None}
        monkeypatch.undo()
        got = await _ask(r, w, {"type": "dash", "id": 2})
        assert got["id"] == 2 and got["data"]["core"]["halted"] is False
        w.close()


def test_the_audit_clock_has_an_index_and_the_schema_is_version_8(conn):
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.VERSION == 10
    row = conn.execute("SELECT tbl_name, sql FROM sqlite_master WHERE name='audit_ts'").fetchone()
    assert tuple(row) == ("audit", "CREATE INDEX audit_ts ON audit(ts)")


def test_recent_activity_never_lists_entries_older_than_a_day(settings, conn):
    conn.execute(
        "INSERT INTO audit(ts, actor, kind, level, decision, detail) VALUES (?,?,?,?,?,?)",
        (now(-2 * 24 * HOUR), "core", "old.one", 1, "done", "{}"),
    )
    audit(conn, "core", "new.one", "done", 0)  # fewer than twelve newer ones exist
    a = snap(conn, settings)["activity"]
    assert [r["kind"] for r in a["recent"]] == ["new.one"] and a["day"]["total"] == 1
