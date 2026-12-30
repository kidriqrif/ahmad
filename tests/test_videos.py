"""The factory loop: when it makes a video, and the limits it keeps. The studio and YouTube are replaced by
fakes, so no network, voice or ffmpeg is used; what is checked is the loop's own rules."""

import hashlib
import json
import sqlite3
from datetime import timedelta
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from ahmad.core import comfy, crosspost, notify, oauth, studio, videos, youtube
from ahmad.core.store import audit, get_state, now, set_state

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
    state = {
        "log": [],
        "texts": [],
        "upload_fails": 0,
        "make_fails": None,
        "id": 0,
        "moving": False,
        "drawn": 0,
    }

    async def write_script(_s, brief, angle, *, transport=None):
        state["log"].append(("script", angle))
        if state["make_fails"]:
            raise studio.Failed(state["make_fails"])
        return studio.Script("Title", "About", (("Say one thing.", "a desk"),) * 3)

    async def clips(_s, script, brief, folder, *, stop, transport=None):
        return state["moving"]  # never the real ComfyUI

    async def awake(*a):
        return True

    async def draw(_s, script, brief, folder, *, stop, transport=None):
        state["drawn"] += 1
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
    monkeypatch.setattr(comfy, "clips", clips)
    monkeypatch.setattr(comfy, "awake", awake)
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


@pytest.mark.parametrize(("moving", "drawn"), [(True, 0), (False, 1)])
async def test_still_pictures_are_drawn_only_when_there_are_no_moving_clips(s, conn, fakes, moving, drawn):
    fakes["moving"] = moving
    assert await videos.tick(s, conn) == "upload"
    assert fakes["drawn"] == drawn


async def test_without_comfyui_only_a_new_video_waits_and_the_owner_is_told_once(s, conn, fakes):
    folder = s.video_dir / "jobs" / "1"
    folder.mkdir(parents=True)
    (folder / "video.mp4").write_bytes(b"x")
    conn.execute(
        "INSERT INTO videos(created, angle, state, title, sha) VALUES (?,0,'rendered','T','abc')", (now(),)
    )
    assert await videos.tick(s, conn, make=False) == "upload"
    fakes["texts"].clear()
    for _ in range(5):
        assert await videos.tick(s, conn, make=False) == "waiting"
    assert len(fakes["texts"]) == 1 and "ComfyUI" in fakes["texts"][0]
    assert not [x for x in fakes["log"] if x[0] == "script"]
    assert await videos.tick(s, conn) == "upload" and get_state(conn, "video.comfy_waits") == "0"


async def test_the_text_about_comfyui_is_kept_until_it_goes_out(s, conn, fakes, monkeypatch):
    async def fails(*_):
        raise notify.Unsent("no")

    with monkeypatch.context() as m:
        m.setattr(notify, "send", fails)
        for _ in range(4):
            await videos.tick(s, conn, make=False)
    await videos.tick(s, conn, make=False)
    await videos.tick(s, conn, make=False)
    assert len(fakes["texts"]) == 1 and "ComfyUI" in fakes["texts"][0]


async def test_a_half_made_video_waits_a_day_for_comfyui_and_no_longer(s, conn, fakes):
    conn.execute("INSERT INTO videos(created, angle, state) VALUES (?,0,'making')", (now(),))
    assert await videos.tick(s, conn, make=False) == "waiting"
    conn.execute("UPDATE videos SET created=?", (now(-timedelta(days=1, minutes=1)),))
    assert await videos.tick(s, conn, make=False) == "upload" and fakes["drawn"] == 1


async def test_there_is_no_daily_limit_and_each_video_takes_the_next_angle(s, conn, fakes):
    for _ in range(5):  # one straight after the other
        assert await videos.tick(s, conn) == "upload"
    assert [x[1] for x in fakes["log"] if x[0] == "script"] == ["one", "two", "one", "two", "one"]
    assert conn.execute("SELECT COUNT(*) FROM videos WHERE state='uploaded'").fetchone()[0] == 5


async def test_a_failed_make_is_texted_once_with_a_fixed_reason(s, conn, fakes):
    fakes["make_fails"] = "the script said something the brief forbids"
    assert await videos.tick(s, conn) == "failed"
    assert fakes["texts"] == ["A video did not get made: the script said something the brief forbids."]
    assert tuple(conn.execute("SELECT state FROM videos").fetchone()) == ("failed",)
    assert await videos.tick(s, conn) == "waiting"  # and it does not hammer: the next try is hours away


async def test_a_failed_upload_is_kept_and_retried_later_then_given_up(s, conn, fakes):
    fakes["upload_fails"] = videos.UPLOAD_LAST
    assert await videos.tick(s, conn) == "upload"
    assert tuple(conn.execute("SELECT state, tries FROM videos").fetchone()) == ("rendered", 1)
    await videos.tick(s, conn)
    await videos.tick(s, conn)
    assert await videos.tick(s, conn) == "waiting"
    assert tuple(conn.execute("SELECT state, tries FROM videos").fetchone()) == ("rendered", 3)
    assert (s.video_dir / "jobs" / "1" / "video.mp4").exists()
    for _ in range(videos.UPLOAD_LAST - videos.UPLOAD_TRIES):
        set_state(conn, "video.upload_after", now(-timedelta(minutes=1)))
        assert await videos.tick(s, conn) == "upload"
    assert tuple(conn.execute("SELECT state, tries FROM videos").fetchone()) == ("failed", videos.UPLOAD_LAST)
    kept, ended = fakes["texts"]
    assert "YouTube could not be reached. I'll keep it" in kept
    assert ended == "A video did not get made: YouTube could not be reached."
    conn.execute("UPDATE videos SET created=?", (now(-timedelta(hours=25)),))
    assert await videos.tick(s, conn) == "waiting"  # counted from the failure, not from when it was begun


async def test_a_render_that_stops_the_service_each_time_is_given_up(s, conn, fakes, monkeypatch):
    class Died(BaseException):
        pass

    async def die(*a, **k):
        raise Died

    monkeypatch.setattr(comfy, "clips", die)
    for _ in range(videos.CUT_LAST):
        with pytest.raises(Died):
            await videos.tick(s, conn)
    assert await videos.tick(s, conn) == "waiting"
    assert [tuple(r) for r in conn.execute("SELECT state FROM videos")] == [("failed",)]
    assert len(fakes["texts"]) == 1 and "again and again" in fakes["texts"][0]


async def test_an_upload_that_may_have_arrived_is_not_retried(s, conn, fakes, monkeypatch):
    async def maybe(*a, **k):
        fakes["log"].append(("upload", "video.mp4"))
        raise crosspost.MaybePosted(youtube.MAYBE)

    monkeypatch.setattr(youtube, "upload", maybe)
    await videos.tick(s, conn)
    await videos.tick(s, conn)
    assert sum(x[0] == "upload" for x in fakes["log"]) == 1
    assert tuple(conn.execute("SELECT state FROM videos").fetchone()) == ("failed",)
    assert fakes["texts"] == [f"A video did not get made: {youtube.MAYBE}."]


@pytest.mark.parametrize("cut", ["stop", "restart"])
async def test_a_render_cut_off_by_a_restart_or_a_stop_carries_on(s, conn, fakes, monkeypatch, cut):
    class Died(BaseException):
        pass

    folder = s.video_dir / "jobs" / "1"

    async def stopped(*a, **k):
        (folder / "scene0.mp4").write_bytes(b"a clip")
        if cut == "restart":
            raise Died
        set_state(conn, "halt", "1")
        raise studio.Failed("I was stopped")

    async def clips(*a, **k):
        assert (folder / "scene0.mp4").read_bytes() == b"a clip"
        return True

    monkeypatch.setattr(comfy, "clips", stopped)
    if cut == "restart":
        with pytest.raises(Died):
            await videos.tick(s, conn)
    else:
        assert await videos.tick(s, conn) == "off" and get_state(conn, "video.cut") == "0"
        set_state(conn, "halt", "0")
    monkeypatch.setattr(comfy, "clips", clips)
    assert await videos.tick(s, conn) == "upload" and "did not" not in " ".join(fakes["texts"])
    assert [x[0] for x in fakes["log"]] == ["script", "voice", "voice", "upload"]  # one script, one video
    assert conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 1


async def test_a_new_video_does_not_take_over_the_count_of_the_last_one(s, conn, fakes, monkeypatch):
    set_state(conn, "video.cut", str(videos.CUT_LAST))  # a crash between the two writes that end a render

    class Died(BaseException):
        pass

    async def dies(*a, **k):
        raise Died

    with monkeypatch.context() as patch:
        patch.setattr(comfy, "clips", dies)
        with pytest.raises(Died):
            await videos.tick(s, conn)
    assert await videos.tick(s, conn) == "upload"


async def cut_off(s, conn, monkeypatch, n=1):
    """A video put down with `n` of its 3 clips made."""
    folder = s.video_dir / "jobs" / "1"

    async def paused(*a, **k):
        for i in range(n):
            (folder / f"scene{i}.mp4").write_bytes(b"a clip")
        raise comfy.Paused("I was stopped")

    with monkeypatch.context() as patch:
        patch.setattr(comfy, "clips", paused)
        assert await videos.tick(s, conn) == "off" and get_state(conn, "video.cut") == "0"
    return folder


async def test_a_kept_script_is_thrown_away_with_its_clips_when_the_brief_changes(
    s, conn, fakes, monkeypatch
):
    folder = await cut_off(s, conn, monkeypatch)
    (s.video_dir / "brief.md").write_text(BRIEF.replace("- plans", "- lists"))

    async def clips(*a, **k):
        assert not list(folder.glob("scene*.mp4"))
        return True

    monkeypatch.setattr(comfy, "clips", clips)
    assert await videos.tick(s, conn) == "upload"
    assert [x[0] for x in fakes["log"]].count("script") == 2


async def test_an_old_clip_that_cannot_be_deleted_never_gets_into_the_new_video(s, conn, fakes, monkeypatch):
    await cut_off(s, conn, monkeypatch)
    (s.video_dir / "brief.md").write_text(BRIEF.replace("- plans", "- lists"))

    def in_use(path, ignore_errors=False, **k):
        if not ignore_errors:
            raise PermissionError(13, "in use")

    monkeypatch.setattr(videos.shutil, "rmtree", in_use)
    await videos.tick(s, conn)
    assert "upload" not in [x[0] for x in fakes["log"]]


async def test_a_stop_while_the_voice_is_made_starts_no_clip(s, conn, fakes, monkeypatch):
    halted = []
    monkeypatch.setattr(videos, "is_halted", lambda conn: bool(halted))

    def narrate(*a):
        halted.append(1)
        return [1.0] * 4

    async def clips(*a, **k):
        pytest.fail("stopped before the first clip")

    monkeypatch.setattr(studio, "narrate", narrate)
    monkeypatch.setattr(comfy, "clips", clips)
    assert await videos.tick(s, conn) == "off"


async def test_a_half_made_video_waits_a_day_for_comfyui_to_be_started(s, conn, fakes, monkeypatch):
    s = s.model_copy(update={"ahmad_comfy_url": "http://127.0.0.1:8188"})
    folder = await cut_off(s, conn, monkeypatch)

    async def asleep(*a):
        return False

    monkeypatch.setattr(comfy, "awake", asleep)
    assert await videos.tick(s, conn) == "off" and (folder / "scene0.mp4").exists()
    assert [x[0] for x in fakes["log"]] == ["script", "voice"]  # nothing is made while it waits
    conn.execute("UPDATE videos SET created=?", (now(-timedelta(days=2)),))
    assert await videos.tick(s, conn) == "upload"


async def test_a_video_with_all_its_clips_needs_no_comfyui(s, conn, fakes, monkeypatch):
    s = s.model_copy(update={"ahmad_comfy_url": "http://127.0.0.1:8188"})
    await cut_off(s, conn, monkeypatch, 3)
    monkeypatch.setattr(comfy, "awake", None)  # not asked
    assert await videos.tick(s, conn) == "upload"


async def test_a_stop_while_the_script_is_written_makes_nothing_more(s, conn, fakes, monkeypatch):
    write = studio.write_script

    async def stopped(*a, **k):
        set_state(conn, "halt", "1")
        return await write(*a, **k)

    monkeypatch.setattr(studio, "write_script", stopped)
    assert await videos.tick(s, conn) == "off"
    assert [x[0] for x in fakes["log"]] == ["script"] and not fakes["drawn"]


async def test_a_voice_that_fails_costs_no_clips(s, conn, fakes, monkeypatch):
    def broken(*a):
        raise studio.Failed("the voice files are missing")

    async def never(*a, **k):
        raise AssertionError("clips were made first")

    monkeypatch.setattr(studio, "narrate", broken)
    monkeypatch.setattr(comfy, "clips", never)
    assert await videos.tick(s, conn) == "failed" and "voice files" in fakes["texts"][0]


async def test_the_next_video_waits_while_something_is_to_be_tried_again(s, conn, fakes):
    fakes["upload_fails"] = 1
    await videos.tick(s, conn)
    assert not videos.settled(conn)
    await videos.tick(s, conn)
    assert videos.settled(conn)
    conn.execute("INSERT INTO posts(video, platform, state) VALUES (1,'tiktok','waiting')")
    assert not videos.settled(conn)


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
        set_state(conn, "video.failed_at", now(-timedelta(hours=9)))
    assert len(fakes["texts"]) == 1  # three failures, one text
    assert await videos.tick(s, conn) == "waiting"  # and now it waits a day, not 8 hours
    set_state(conn, "video.failed_at", now(-timedelta(hours=25)))
    fakes["make_fails"] = None
    assert await videos.tick(s, conn) == "upload"
    fakes["texts"].clear()
    set_state(conn, "video.failed_at", now(-timedelta(hours=9)))
    fakes["make_fails"] = "the image service is busy"
    await videos.tick(s, conn)
    assert len(fakes["texts"]) == 1  # a new run of failures is texted again


@pytest.fixture
def platforms(s, monkeypatch):
    """Fake Facebook and TikTok. `calls` records each post; `fail` holds the platforms whose post fails."""
    state = {"calls": [], "fail": set(), "boom": set()}

    def make(name):
        async def post(_s, _conn, path, title, description, *, transport=None):
            state["calls"].append((name, path.name, title))
            if name in state["boom"]:
                raise ValueError("MARKER-SECRET")
            if name in state["fail"]:
                raise oauth.Unreadable(f"{name} could not be reached")
            return f"{name}-id"

        return post

    table = {n: (lambda _s: True, make(n)) for n in ("facebook", "instagram", "tiktok")}
    monkeypatch.setattr(crosspost, "platforms", lambda: table)
    return state


def on(s, names, privacy="public"):
    """Switch platforms on. Crossposting starts only once YouTube is public, so that is the default here."""
    return s.model_copy(update={"crosspost_to": names, "youtube_privacy": privacy})


async def test_nothing_is_crossposted_until_a_platform_is_switched_on(s, conn, fakes, platforms):
    await videos.tick(s, conn)
    assert platforms["calls"] == [] and conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0


async def test_a_platform_that_is_switched_on_gets_the_video_and_the_files_are_cleaned_after(
    s, conn, fakes, platforms
):
    s = on(s, "tiktok, Facebook, nonsense")
    await videos.tick(s, conn)
    assert [c[0] for c in platforms["calls"]] == [
        "facebook",
        "tiktok",
    ]  # a fixed order, unknown names ignored
    assert {tuple(r) for r in conn.execute("SELECT platform, state FROM posts")} == {
        ("facebook", "posted"),
        ("tiktok", "posted"),
    }
    assert [x for x in fakes["texts"] if "also on" in x] == [
        "The video is also on Facebook.",
        "The video is also on TikTok.",
    ]
    assert not (s.video_dir / "jobs" / "1").exists()


async def test_a_platform_that_is_not_set_up_is_skipped(s, conn, fakes, platforms, monkeypatch):
    monkeypatch.setattr(crosspost, "platforms", lambda: {"facebook": (lambda _s: False, None)})
    await videos.tick(on(s, "facebook"), conn)
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0


async def test_a_failing_post_is_retried_then_given_up_without_hurting_the_others(s, conn, fakes, platforms):
    s = on(s, "facebook,tiktok")
    platforms["fail"].add("facebook")
    await videos.tick(s, conn)
    assert {tuple(r) for r in conn.execute("SELECT platform, state, tries FROM posts")} == {
        ("facebook", "waiting", 1),
        ("tiktok", "posted", 1),
    }
    assert (s.video_dir / "jobs" / "1" / "video.mp4").exists()  # still needed for the retry
    await videos.tick(s, conn)
    await videos.tick(s, conn)
    assert tuple(conn.execute("SELECT state, tries FROM posts WHERE platform='facebook'").fetchone()) == (
        "failed",
        3,
    )
    assert [x for x in fakes["texts"] if "did not reach" in x] == [
        "The video did not reach Facebook: facebook could not be reached."
    ]
    assert not (s.video_dir / "jobs" / "1").exists()


async def test_an_unexpected_post_error_is_not_retried_and_shows_only_its_type(s, conn, fakes, platforms):
    platforms["boom"].add("tiktok")
    await videos.tick(on(s, "tiktok"), conn)
    assert tuple(conn.execute("SELECT state, tries FROM posts").fetchone()) == ("failed", 1)
    texts = " ".join(fakes["texts"])
    assert "ValueError" in texts and "MARKER-SECRET" not in texts


async def test_a_post_cut_off_by_a_restart_is_not_retried(s, conn, fakes, platforms):
    s = on(s, "facebook")
    conn.execute(
        "INSERT INTO videos(created, angle, state, title, sha) VALUES (?,0,'uploaded','T','x')", (now(),)
    )
    conn.execute("INSERT INTO posts(video, platform, state, tries) VALUES (1,'facebook','posting',1)")
    (s.video_dir / "brief.md").unlink()  # no new video in this pass
    await videos.tick(s, conn)
    assert platforms["calls"] == [] and "check Facebook" in " ".join(fakes["texts"])
    assert tuple(conn.execute("SELECT state FROM posts").fetchone()) == ("failed",)


@pytest.mark.parametrize("privacy", ["private", "unlisted"])
async def test_nothing_is_crossposted_while_youtube_is_not_public(s, conn, fakes, platforms, privacy):
    await videos.tick(on(s, "facebook,tiktok", privacy), conn)
    assert tuple(conn.execute("SELECT state FROM videos").fetchone()) == ("uploaded",)
    assert platforms["calls"] == [] and conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0


async def test_waiting_posts_wait_for_youtube_to_be_public(s, conn, fakes, platforms):
    platforms["fail"].add("facebook")
    await videos.tick(on(s, "facebook"), conn)  # the post fails once and stays waiting, with its files
    assert len(platforms["calls"]) == 1
    platforms["fail"].clear()
    await videos.tick(on(s, "facebook", "private"), conn)
    assert len(platforms["calls"]) == 1  # not tried while YouTube is private
    assert tuple(conn.execute("SELECT state, tries FROM posts").fetchone()) == ("waiting", 1)
    assert (s.video_dir / "jobs" / "1" / "video.mp4").exists()
    await videos.tick(on(s, "facebook"), conn)
    assert tuple(conn.execute("SELECT state FROM posts").fetchone()) == ("posted",)
    assert not (s.video_dir / "jobs" / "1").exists()


async def test_a_switched_on_platform_that_is_not_set_up_is_texted_once(
    s, conn, fakes, platforms, monkeypatch
):
    s = on(s, "facebook")
    ready = {"facebook": False}
    post = crosspost.platforms()["facebook"][1]
    monkeypatch.setattr(crosspost, "platforms", lambda: {"facebook": (lambda _s: ready["facebook"], post)})
    unset = "Facebook is switched on but not set up, so the video was not posted there."

    async def next_video():
        conn.execute(
            "UPDATE videos SET created=?, uploaded=?", (now(-timedelta(days=2)),) * 2
        )  # past the caps
        await videos.tick(s, conn)

    await videos.tick(s, conn)
    await next_video()
    assert fakes["texts"].count(unset) == 1  # two uploads, one text
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
    ready["facebook"] = True
    await next_video()
    assert tuple(conn.execute("SELECT state FROM posts").fetchone()) == ("posted",)
    ready["facebook"] = False
    await next_video()
    assert fakes["texts"].count(unset) == 2  # set up once, broken again: texted again


async def test_the_upload_and_its_waiting_posts_are_saved_together(s, conn, fakes, platforms):
    conn.execute(
        "CREATE TRIGGER no_tiktok BEFORE INSERT ON posts WHEN NEW.platform='tiktok'"
        " BEGIN SELECT RAISE(ABORT, 'stop'); END"
    )
    with pytest.raises(sqlite3.IntegrityError):
        await videos.tick(on(s, "facebook,tiktok"), conn)  # facebook's row goes in first, then tiktok's fails
    assert tuple(conn.execute("SELECT state FROM videos").fetchone()) == ("uploading",)
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0 and not conn.in_transaction


async def test_a_post_that_may_already_be_up_is_never_retried(s, conn, fakes, platforms, monkeypatch):
    async def maybe(_s, _conn, path, title, description, *, transport=None):
        platforms["calls"].append(("facebook", path.name, title))
        raise crosspost.MaybePosted("Facebook may already have it, so check the page")

    monkeypatch.setattr(crosspost, "platforms", lambda: {"facebook": (lambda _s: True, maybe)})
    s = on(s, "facebook")
    await videos.tick(s, conn)
    (s.video_dir / "brief.md").unlink()  # no new video in the passes below
    await videos.tick(s, conn)
    assert len(platforms["calls"]) == 1  # one try only: a second could post it twice
    assert tuple(conn.execute("SELECT state, tries FROM posts").fetchone()) == ("failed", 1)
    assert [x for x in fakes["texts"] if "did not reach" in x] == [
        "The video did not reach Facebook: Facebook may already have it, so check the page."
    ]


async def test_a_post_waiting_for_a_platform_that_is_no_longer_listed_is_not_sent(s, conn, fakes, platforms):
    s = on(s, "facebook, tiktok")
    platforms["fail"].update({"facebook", "tiktok"})
    await videos.tick(s, conn)  # both fail once and stay waiting
    assert len(platforms["calls"]) == 2
    (s.video_dir / "brief.md").unlink()  # no new video in the passes below
    await videos.tick(on(s, "tiktok"), conn)  # facebook was removed from the list
    assert [c[0] for c in platforms["calls"]] == ["facebook", "tiktok", "tiktok"]
    assert {tuple(r) for r in conn.execute("SELECT platform, state FROM posts")} == {
        ("facebook", "failed"),
        ("tiktok", "waiting"),
    }


async def test_a_waiting_post_is_tried_once_in_a_pass_even_when_a_new_video_is_made(
    s, conn, fakes, platforms
):
    s = on(s, "tiktok")
    platforms["fail"].add("tiktok")
    await videos.tick(s, conn)  # video 1: uploaded, its TikTok post fails once and waits
    before = len(platforms["calls"])
    await videos.tick(s, conn)  # video 2 is made in this pass
    assert (
        len(platforms["calls"]) - before == 2
    )  # one try for video 1 and one for video 2, not two for video 1
    assert {tuple(r) for r in conn.execute("SELECT video, tries FROM posts")} == {(1, 2), (2, 1)}


async def test_a_post_for_a_removed_platform_is_failed_even_while_youtube_is_private(
    s, conn, fakes, platforms
):
    platforms["fail"].add("facebook")
    await videos.tick(on(s, "facebook"), conn)  # the post fails once and waits, with its files
    assert (s.video_dir / "jobs" / "1").exists()
    await videos.tick(on(s, "tiktok", "private"), conn)  # Facebook is dropped and YouTube is private
    assert tuple(conn.execute("SELECT state FROM posts").fetchone()) == ("failed",)
    assert not (s.video_dir / "jobs" / "1").exists()


async def test_a_platform_gets_every_video_however_many_in_a_day(s, conn, fakes, platforms):
    s = on(s, "tiktok")
    for _ in range(5):
        await videos.tick(s, conn)
    assert len(platforms["calls"]) == 5
    assert [tuple(r) for r in conn.execute("SELECT state, tries FROM posts")] == [("posted", 1)] * 5


@pytest.mark.parametrize("during", ["facebook", "upload", "retry"])
async def test_stop_during_a_pass_starts_nothing_more_and_a_resume_carries_on(
    s, conn, fakes, platforms, monkeypatch, during
):
    s = on(s, "facebook,tiktok")
    stop = {"at": None}
    table = crosspost.platforms()
    upload = youtube.upload

    def halting(name, real):
        async def call(*a, **k):
            if stop["at"] == name:
                set_state(conn, "halt", "1")
            return await real(*a, **k)

        return call

    table["facebook"] = (lambda _s: True, halting("facebook", table["facebook"][1]))
    monkeypatch.setattr(youtube, "upload", halting("upload", upload))
    if during == "retry":  # a retry of video 1 is running while video 2 waits to be uploaded
        platforms["fail"].add("facebook")
        await videos.tick(s, conn)
        platforms["fail"].clear()
        conn.execute(
            "INSERT INTO videos(created, angle, state, title, sha) VALUES (?,1,'rendered','T','y')", (now(),)
        )
        (s.video_dir / "jobs" / "2").mkdir(parents=True)
        (s.video_dir / "jobs" / "2" / "video.mp4").write_bytes(b"two")
    stop["at"] = "facebook" if during == "retry" else during
    platforms["calls"].clear()
    await videos.tick(s, conn)
    if during == "facebook":
        assert [c[0] for c in platforms["calls"]] == ["facebook"]
        assert tuple(conn.execute("SELECT state, tries FROM posts WHERE platform='tiktok'").fetchone()) == (
            "waiting",
            0,
        )
    elif during == "upload":
        assert platforms["calls"] == []
    else:
        assert tuple(conn.execute("SELECT state, tries FROM videos WHERE id=2").fetchone()) == ("rendered", 0)
    stop["at"] = None
    set_state(conn, "halt", "0")
    await videos.tick(s, conn)
    assert {r[0] for r in conn.execute("SELECT state FROM posts")} == {"posted"}
    assert {r[0] for r in conn.execute("SELECT state FROM videos")} == {"uploaded"}


async def test_a_post_stopped_on_its_way_waits_with_no_try_spent(s, conn, fakes, monkeypatch):
    async def stopped(*a, **k):
        set_state(conn, "halt", "1")
        raise oauth.Unreadable("I was stopped")

    monkeypatch.setattr(crosspost, "platforms", lambda: {"facebook": (lambda _s: True, stopped)})
    await videos.tick(s.model_copy(update={"crosspost_to": "facebook", "youtube_privacy": "public"}), conn)
    assert tuple(conn.execute("SELECT state, tries FROM posts").fetchone()) == ("waiting", 0)


def went_up(conn, about, days=13, *, public=1, views=None, watched=50.0):
    """A video that went up `days` ago; with `views`, one whose first week was already read."""
    n = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
    at = now(-timedelta(days=days))
    conn.execute(
        "INSERT INTO videos(created, angle, state, youtube, uploaded, about, public, views, watched)"
        " VALUES (?,0,'uploaded',?,?,?,?,?,?)",
        (at, f"video{n}", at, about, public, views, None if views is None else watched),
    )
    return f"video{n}"


@pytest.fixture
def numbers(monkeypatch):
    """Stands in for YouTube's numbers: `asked` holds each day's question, `answer` what comes back."""
    state = {"asked": [], "answer": lambda video: (10, 50.0)}

    async def results(_s, wanted, *, stop, transport=None):
        state["asked"].append(dict(wanted))
        return {v: got for v, _ in wanted if (got := state["answer"](v))}

    monkeypatch.setattr(youtube, "results", results)
    return state


async def test_only_public_videos_of_the_right_age_are_read_and_only_once(s, conn, fakes, numbers):
    due = went_up(conn, "one")
    went_up(conn, "one", public=0)  # nobody could see it, so its zero says nothing about the angle
    went_up(conn, "one", days=11)  # its week may not be counted yet
    went_up(conn, "one", days=31)
    went_up(conn, "one", views=3)
    await videos.tick(s, conn)
    assert [list(a) for a in numbers["asked"]] == [[due]]
    uploaded = conn.execute("SELECT uploaded FROM videos WHERE youtube=?", (due,)).fetchone()[0]
    assert numbers["asked"][0][due].isoformat() == uploaded
    row = conn.execute("SELECT views, watched FROM videos WHERE youtube=?", (due,)).fetchone()
    assert tuple(row) == (10, 50.0)
    set_state(conn, "video.read_at", "")
    await videos.tick(s, conn)
    assert len(numbers["asked"]) == 1


async def test_a_video_without_an_answer_is_asked_again_the_next_day(s, conn, fakes, numbers):
    video, numbers["answer"] = went_up(conn, "one"), lambda v: None
    await videos.tick(s, conn)
    await videos.tick(s, conn)
    assert len(numbers["asked"]) == 1
    set_state(conn, "video.read_at", now(-timedelta(hours=25)))
    await videos.tick(s, conn)
    assert [list(a) for a in numbers["asked"]] == [[video]] * 2


@pytest.mark.parametrize("privacy", ["private", "unlisted", "public"])
async def test_an_upload_remembers_its_angle_and_whether_people_could_see_it(s, conn, fakes, privacy):
    await videos.tick(s.model_copy(update={"youtube_privacy": privacy}), conn)
    row = tuple(conn.execute("SELECT about, public FROM videos").fetchone())
    assert row == ("one", int(privacy == "public"))


@pytest.mark.parametrize(
    ("error", "texts"),
    [(youtube.NotAllowed("sign in again"), 1), (oauth.Unreadable("no answer"), 0), (KeyError("SECRET"), 0)],
)
async def test_numbers_that_cannot_be_read_never_stop_a_video(
    s, conn, fakes, numbers, monkeypatch, error, texts
):
    async def refused(*a, **k):
        raise error

    went_up(conn, "one")
    monkeypatch.setattr(youtube, "results", refused)
    for _ in range(2):
        assert await videos.tick(s, conn) == "upload"
        set_state(conn, "video.read_at", "")
    told = [t for t in fakes["texts"] if "can't see" in t]
    assert told == ["I can't see how your videos do. To fix it, sign in again."] * texts
    assert "SECRET" not in str([tuple(r) for r in conn.execute("SELECT detail FROM audit")])


@pytest.mark.parametrize("n", [1, 2, 3, 4, 6])
def test_every_angle_keeps_its_turn_however_badly_it_does(conn, monkeypatch, n):
    angles = tuple(f"angle {i}" for i in range(n))
    for _ in range(videos.ENOUGH):
        went_up(conn, angles[-1], views=100)
    monkeypatch.setattr(videos.random, "choices", lambda places, weights: [places[-1]])
    picked = []
    for _ in range(3 * n):
        picked.append(videos._pick(conn, angles))
        went_up(conn, angles[picked[-1]])
    assert set(picked) == set(range(n)) and picked.count(n - 1) >= 2 * n


def test_an_angle_that_does_better_is_picked_more(conn, monkeypatch):
    weights = []
    monkeypatch.setattr(videos.random, "choices", lambda places, w: weights.append(w) or [0])
    for views in (200, 200, 200, 200, 90_000):  # one lucky video does not decide
        went_up(conn, "good", views=views)
    for _ in range(videos.ENOUGH):
        went_up(conn, "weak", views=100)
        went_up(conn, "good", days=61, views=1)  # too old to count
    went_up(conn, "new", views=9_000)  # not enough results yet: taken as average
    videos._pick(conn, ("weak", "good", "new"))
    assert weights == [[5_000, 10_000, 7_500]]


def test_without_enough_results_the_angles_take_turns(conn, monkeypatch):
    monkeypatch.setattr(videos.random, "choices", None)
    picked = []
    for i in range(4):
        picked.append(videos._pick(conn, ("one", "two")))
        went_up(conn, "one", views=0 if i % 2 else None)
    for _ in range(videos.ENOUGH):
        went_up(conn, "one", views=0)  # nobody watches anything yet, which says nothing
        picked.append(videos._pick(conn, ("one", "two")))
    assert picked == [0, 1, 0, 1, 1, 0, 1, 0, 1]


async def test_the_summary_comes_once_a_week_and_names_the_best_and_the_worst(s, conn, fakes, numbers):
    for _ in range(videos.ENOUGH):
        went_up(conn, "one")
        went_up(conn, "two")
    numbers["answer"] = lambda v: (300, 50.0) if int(v[5:]) % 2 else (10, 50.0)
    await videos.tick(s, conn)
    assert fakes["texts"][0] == (
        "How your videos do: the last 10 I could check got 1,550 views in their first week."
        ' "two" works best, so I make more of those. "one" works least.'
    )
    for days, told in ((None, 1), (6, 1), (8, 2)):
        went_up(conn, "one")
        set_state(conn, "video.read_at", "")
        if days:
            set_state(conn, "video.told_at", now(-timedelta(days=days)))
        await videos.tick(s, conn)
        assert sum("How your videos do" in t for t in fakes["texts"]) == told


async def test_the_summary_counts_every_video_it_read(s, conn, fakes, numbers):
    went_up(conn, "one", days=29)  # after weeks of rest, only old ones are left to read
    assert await videos.tick(s, conn) == "upload"
    assert "the last 1 I could check got 10 views" in fakes["texts"][0]


async def test_a_summary_that_did_not_go_out_is_sent_with_the_next_reading(
    s, conn, fakes, numbers, monkeypatch
):
    async def down(*a):
        raise notify.Unsent("down")

    went_up(conn, "one")
    with monkeypatch.context() as patch:
        patch.setattr(notify, "send", down)
        await videos._learn(s, conn, None)
    went_up(conn, "one")
    set_state(conn, "video.read_at", "")
    await videos._learn(s, conn, None)
    assert len(fakes["texts"]) == 1 and "the last 2 I could check" in fakes["texts"][0]


async def test_a_slow_reading_ends_and_the_video_is_made(s, conn, fakes, monkeypatch):
    clock, stops = [0.0], []  # checked at the end: a problem inside the reading is never raised

    async def slow(_s, wanted, *, stop, transport=None):
        stops.append(stop())
        clock[0] += videos.READ_SECONDS + 1
        stops.append(stop())
        return {}

    went_up(conn, "one")
    monkeypatch.setattr(videos, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(youtube, "results", slow)
    assert await videos.tick(s, conn) == "upload" and stops == [False, True]


async def test_a_stop_during_the_reading_sends_no_summary(s, conn, fakes, monkeypatch):
    stops = []

    async def results(_s, wanted, *, stop, transport=None):
        stops.append(stop())
        set_state(conn, "halt", "1")
        stops.append(stop())
        return {wanted[0][0]: (10, 50.0)}

    went_up(conn, "one")
    monkeypatch.setattr(youtube, "results", results)
    assert await videos.tick(s, conn) == "off" and fakes["texts"] == []
    assert stops == [False, True]


async def test_the_owner_hears_of_each_loss_of_the_numbers_even_when_a_text_fails(
    s, conn, fakes, numbers, monkeypatch
):
    sent, down = notify.send, [True]

    async def send(_s, text):
        if down:
            down.pop()
            raise notify.Unsent("down")
        await sent(_s, text)

    def refuse(video):
        raise youtube.NotAllowed("sign in again")

    monkeypatch.setattr(notify, "send", send)
    set_state(conn, "video.told_at", now())
    told = []
    for answer in (refuse, refuse, refuse, lambda v: (1, 1.0), refuse):
        went_up(conn, "one")
        numbers["answer"] = answer
        set_state(conn, "video.read_at", "")
        await videos._learn(s, conn, None)
        told.append(len(fakes["texts"]))
    assert told == [0, 1, 1, 1, 2]


async def test_a_video_begun_by_the_version_before_goes_on(s, conn, fakes, monkeypatch):
    folder = await cut_off(s, conn, monkeypatch)
    (saved,) = s.video_dir.rglob("script.json")
    brief = studio.parse_brief((s.video_dir / "brief.md").read_text("utf-8"))
    kept = json.loads(saved.read_text("utf-8")) | {"brief": hashlib.sha256(repr(brief).encode()).hexdigest()}
    saved.write_text(json.dumps(kept), "utf-8")
    videos.change_angle(s, "three")
    make, seen = comfy.clips, []

    async def clips(*a, **k):
        seen.append((folder / "scene0.mp4").read_bytes())
        return await make(*a, **k)

    monkeypatch.setattr(comfy, "clips", clips)
    await videos.tick(s, conn)
    assert len([x for x in fakes["log"] if x[0] == "script"]) == 1
    assert seen == [b"a clip"]


async def test_a_half_made_video_keeps_its_angle_when_the_brief_is_reordered(s, conn, fakes, monkeypatch):
    await cut_off(s, conn, monkeypatch)
    (s.video_dir / "brief.md").write_text(BRIEF.replace("- one\n- two", "- two\n- one"))
    await videos.tick(s, conn)
    assert [x[1] for x in fakes["log"] if x[0] == "script"] == ["one"]  # its script and clips are kept
    (s.video_dir / "brief.md").write_text(BRIEF.replace("- one\n- two", "- three"))
    conn.execute("UPDATE videos SET state='making'")
    await videos.tick(s, conn)  # its angle is gone from the brief
    assert conn.execute("SELECT about FROM videos").fetchone()[0] == "three"


async def test_the_owner_is_told_to_check_even_after_an_earlier_failure(
    s, conn, fakes, platforms, monkeypatch
):
    async def maybe(*a, **k):
        raise crosspost.MaybePosted(youtube.MAYBE)

    async def maybe_there(*a, **k):
        raise crosspost.MaybePosted("Facebook may already have it, so check the page")

    set_state(conn, "post.failing.facebook", "1")
    monkeypatch.setattr(crosspost, "platforms", lambda: {"facebook": (lambda _s: True, maybe_there)})
    await videos.tick(on(s, "facebook"), conn)
    assert any("check the page" in x for x in fakes["texts"])
    set_state(conn, "video.failing", "1")
    monkeypatch.setattr(youtube, "upload", maybe)
    conn.execute(
        "UPDATE videos SET created='2020-01-01T00:00:00+00:00', uploaded='2020-01-01T00:00:00+00:00'"
    )
    await videos.tick(on(s, "facebook"), conn)
    assert fakes["texts"][-1] == f"A video did not get made: {youtube.MAYBE}."


@pytest.mark.parametrize("what", ["video", "post"])
async def test_a_warning_to_look_that_did_not_go_out_is_sent_later(
    s, conn, fakes, platforms, monkeypatch, what
):
    s, state = on(s, "facebook"), "uploading" if what == "video" else "uploaded"
    conn.execute(
        "INSERT INTO videos(created, angle, state, title, sha) VALUES (?,0,?,'T','x')", (now(), state)
    )
    if what == "post":
        conn.execute("INSERT INTO posts(video, platform, state, tries) VALUES (1,'facebook','posting',1)")
    (s.video_dir / "brief.md").unlink()
    works = notify.send

    async def down(*a, **k):
        raise notify.Unsent("down")

    monkeypatch.setattr(notify, "send", down)
    await videos.tick(s, conn)
    monkeypatch.setattr(notify, "send", works)
    await videos.tick(s, conn)
    await videos.tick(s, conn)
    assert sum("before anything else" in t for t in fakes["texts"]) == 1


async def test_a_long_list_of_warnings_goes_out_whole_and_in_parts(s, conn, fakes, monkeypatch):
    lines = [f"Warning {n}: check Facebook before anything else. {'x' * 60}" for n in range(100)]
    set_state(conn, "video.unsaid", "\n".join(lines))
    sent = []

    async def once(s, text):
        if len(sent) == 1 and not down.pop():
            raise notify.Unsent("down")
        sent.append(text)

    down = [True, False]  # the second text fails the first time
    monkeypatch.setattr(notify, "send", once)
    await videos._tell_kept(s, conn)
    assert len(sent) == 1 and get_state(conn, "video.unsaid").startswith("Warning ")
    await videos._tell_kept(s, conn)
    assert "\n".join(sent).splitlines() == lines and max(map(len, sent)) <= notify.MAX_TEXT
    assert get_state(conn, "video.unsaid") == ""


async def test_a_crash_while_an_upload_is_given_up_on_does_not_lose_the_warning(s, conn, fakes, monkeypatch):
    conn.execute(
        "INSERT INTO videos(created, angle, state, title, sha) VALUES (?,0,'uploading','T','x')", (now(),)
    )
    (s.video_dir / "brief.md").unlink()

    def killed(*a, **k):
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(videos.shutil, "rmtree", killed)
        with pytest.raises(SystemExit):
            await videos.tick(s, conn)
    await videos.tick(s, conn)
    assert sum("check the channel" in t for t in fakes["texts"]) == 1
