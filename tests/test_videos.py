"""The factory loop: when it makes a video, and the limits it keeps. The studio and YouTube are replaced by
fakes, so no network, voice or ffmpeg is used; what is checked is the loop's own rules."""

from datetime import timedelta

import pytest
from pydantic import SecretStr

from ahmad.core import notify, oauth, studio, videos, youtube
from ahmad.core.store import audit, now, set_state

BRIEF = (
    "# Laree\n## URL\nhttps://laree.example\n## What it is\nA planner.\n## Allowed claims\n- plans\n"
    "## Never say\n- guaranteed\n## Angles\n- one\n- two\n"
)


@pytest.fixture
def s(settings):
    s = settings.model_copy(
        update={
            "youtube_client_id": "id",
            "youtube_client_secret": SecretStr("secret"),
            "youtube_refresh_token": SecretStr("refresh"),
            "telegram_bot_token": SecretStr("123456:" + "a" * 30),
            "telegram_owner_chat_id": "42",
        }
    )
    (s.video_dir).mkdir(parents=True)
    (s.video_dir / "brief.md").write_text(BRIEF)
    return s


@pytest.fixture
def fakes(monkeypatch):
    """Stand-ins for every outside step. `log` records what happened; `texts` what the owner was told."""
    state = {"log": [], "texts": [], "upload_fails": 0, "make_fails": None, "id": 0}

    async def write_script(_s, brief, angle, *, transport=None):
        state["log"].append(("script", angle))
        if state["make_fails"]:
            raise studio.Failed(state["make_fails"])
        return studio.Script("Title", "About", (("Say one thing.", "a desk"),) * 3)

    async def draw(_s, script, brief, folder, *, transport=None):
        return []

    def narrate(models, voice, lines, out):
        state["log"].append(("voice", voice))
        return [1.0] * len(lines)

    def render(folder, lines, lengths):
        state["id"] += 1
        (folder / "video.mp4").write_bytes(b"video %d" % state["id"])  # a different file each time
        return folder / "video.mp4"

    async def upload(_s, path, title, description, tags=(), *, transport=None):
        if state["upload_fails"]:
            state["upload_fails"] -= 1
            raise oauth.Unreadable("YouTube could not be reached")
        state["log"].append(("upload", path.name))
        return f"vid{state['id']:08d}"

    async def send(_s, text):
        state["texts"].append(text)

    monkeypatch.setattr(studio, "write_script", write_script)
    monkeypatch.setattr(studio, "draw", draw)
    monkeypatch.setattr(studio, "narrate", narrate)
    monkeypatch.setattr(studio, "render", render)
    monkeypatch.setattr(studio, "ensure_models", lambda source, target: target)
    monkeypatch.setattr(youtube, "upload", upload)
    monkeypatch.setattr(notify, "send", send)
    return state


async def test_nothing_happens_until_youtube_is_signed_in(settings, conn, fakes):
    assert await videos.tick(settings, conn) == "off" and not fakes["log"]


async def test_nothing_happens_while_halted(s, conn, fakes):
    set_state(conn, "halt", "1")
    assert await videos.tick(s, conn) == "off" and not fakes["log"]


async def test_a_missing_brief_makes_no_video_and_the_owner_is_told_once(s, conn, fakes):
    (s.video_dir / "brief.md").unlink()
    assert await videos.tick(s, conn) == "no brief" and await videos.tick(s, conn) == "no brief"
    assert len(fakes["texts"]) == 1 and not fakes["log"]
    (s.video_dir / "brief.md").write_text(BRIEF)
    assert await videos.tick(s, conn) == "upload"  # the brief is there now: made and uploaded in one go
    assert [x[0] for x in fakes["log"]] == ["script", "voice", "upload"]


async def test_a_video_is_made_uploaded_and_the_owner_gets_the_link(s, conn, fakes):
    assert await videos.tick(s, conn) == "upload"
    assert fakes["log"] == [("script", "one"), ("voice", "am_michael"), ("upload", "video.mp4")]
    row = tuple(conn.execute("SELECT state, youtube FROM videos").fetchone())
    assert row == ("uploaded", "vid00000001")
    assert fakes["texts"] == ["A new video is up (private): https://youtu.be/vid00000001"]
    assert not (s.video_dir / "jobs" / "1").exists()  # its own work files are cleaned up
    assert tuple(conn.execute("SELECT decision FROM audit WHERE kind='video.upload'").fetchone()) == (
        "uploaded",
    )


async def test_the_next_video_waits_eight_hours_and_takes_the_next_angle(s, conn, fakes):
    await videos.tick(s, conn)
    assert await videos.tick(s, conn) == "waiting"
    conn.execute("UPDATE videos SET created=?", (now(-timedelta(hours=9)),))
    await videos.tick(s, conn)
    assert [x[1] for x in fakes["log"] if x[0] == "script"] == ["one", "two"]


async def test_never_more_than_three_uploads_a_day(s, conn, fakes):
    for _ in range(3):
        await videos.tick(s, conn)
        conn.execute("UPDATE videos SET created=?", (now(-timedelta(hours=9)),))
    assert await videos.tick(s, conn) == "waiting"
    assert conn.execute("SELECT COUNT(*) FROM videos WHERE state='uploaded'").fetchone()[0] == 3


async def test_a_failed_make_is_texted_once_with_a_fixed_reason(s, conn, fakes):
    fakes["make_fails"] = "the script said something the brief forbids"
    assert await videos.tick(s, conn) == "failed"
    assert fakes["texts"] == ["A video did not get made: the script said something the brief forbids."]
    assert tuple(conn.execute("SELECT state FROM videos").fetchone()) == ("failed",)
    assert await videos.tick(s, conn) == "waiting"  # and it does not hammer: the next try is hours away


async def test_a_failed_upload_is_retried_then_given_up(s, conn, fakes):
    fakes["upload_fails"] = 3
    assert await videos.tick(s, conn) == "upload"
    assert tuple(conn.execute("SELECT state, tries FROM videos").fetchone()) == ("rendered", 1)
    await videos.tick(s, conn)
    await videos.tick(s, conn)
    assert tuple(conn.execute("SELECT state, tries FROM videos").fetchone()) == ("failed", 3)
    assert fakes["texts"] == ["A video did not get made: YouTube could not be reached."]


async def test_a_job_that_died_with_the_service_is_written_off(s, conn, fakes):
    conn.execute(
        "INSERT INTO videos(created, angle, state) VALUES (?,0,'making')", (now(-timedelta(hours=3)),)
    )
    await videos.tick(s, conn)
    assert tuple(conn.execute("SELECT state FROM videos WHERE id=1").fetchone()) == ("failed",)


async def test_the_same_file_is_never_uploaded_twice(s, conn, fakes):
    audit(conn, "core", "x", "x")
    conn.execute(
        "INSERT INTO videos(created, angle, state, sha, youtube, uploaded)"
        " VALUES (?,0,'uploaded','abc','old',?)",
        (now(-timedelta(hours=1)), now(-timedelta(hours=1))),
    )
    conn.execute(
        "INSERT INTO videos(created, angle, state, title, sha) VALUES (?,1,'rendered','T','abc')", (now(),)
    )
    await videos.tick(s, conn)
    assert not any(x[0] == "upload" for x in fakes["log"])
    assert tuple(conn.execute("SELECT state FROM videos WHERE id=2").fetchone()) == ("failed",)


async def test_an_upload_cut_off_by_a_restart_is_not_retried_and_the_owner_is_told(s, conn, fakes):
    conn.execute(
        "INSERT INTO videos(created, angle, state, title, sha) VALUES (?,0,'uploading','T','abc')", (now(),)
    )
    await videos.tick(s, conn)
    assert tuple(conn.execute("SELECT state FROM videos WHERE id=1").fetchone()) == ("failed",)
    assert not any(x[0] == "upload" for x in fakes["log"]) and "check the channel" in fakes["texts"][0]


async def test_an_unexpected_upload_error_is_not_retried_and_its_text_stays_out_of_the_message(
    s, conn, fakes, monkeypatch
):
    async def boom(*a, **k):
        raise ValueError("https://upload.example/?upload_id=SECRET")

    monkeypatch.setattr(youtube, "upload", boom)
    await videos.tick(s, conn)
    assert tuple(conn.execute("SELECT state FROM videos").fetchone()) == ("failed",)
    assert fakes["texts"] and "SECRET" not in fakes["texts"][0] and "ValueError" in fakes["texts"][0]


async def test_failures_are_texted_once_until_a_video_goes_up(s, conn, fakes):
    fakes["make_fails"] = "the image service is busy"
    for _ in range(3):
        await videos.tick(s, conn)
        conn.execute("UPDATE videos SET created=?", (now(-timedelta(hours=9)),))
    assert len(fakes["texts"]) == 1  # three failures, one text
    assert await videos.tick(s, conn) == "waiting"  # and now it waits a day, not 8 hours
    conn.execute("UPDATE videos SET created=?", (now(-timedelta(hours=25)),))
    fakes["make_fails"] = None
    assert await videos.tick(s, conn) == "upload"
    fakes["texts"].clear()
    conn.execute("UPDATE videos SET created=?", (now(-timedelta(hours=9)),))
    fakes["make_fails"] = "the image service is busy"
    await videos.tick(s, conn)
    assert len(fakes["texts"]) == 1  # a new run of failures is texted again
