"""The video factory's loop (spec/SPEC-uploads.md, section 7): now and then make one video from the owner's
brief, upload it to the owner's YouTube channel, and text the owner the link. Every outside step is passed in
or reached through a fake-able module, so tests never touch the network, a voice or ffmpeg.

Rules kept here: nothing while halted; no video until the brief file exists and is complete; no limit on
videos a day but the platforms' own (owner, 2026-12-24); after a failed video a wait of 8 hours (24 after
three in a row); the same file is never uploaded twice; the owner is texted once per run of failures, with a
fixed reason and nothing else."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from datetime import timedelta
from pathlib import Path

import httpx

from ahmad.core import comfy, crosspost, notify, oauth, studio, youtube
from ahmad.core.config import Settings
from ahmad.core.store import audit, get_state, is_halted, now, set_state

AFTER_FAIL = timedelta(hours=8)  # after a failed video, a new one no sooner than this
PAUSE = timedelta(hours=24)  # ... and this long after three failures in a row
UPLOAD_TRIES = 3  # one after the other; the video is kept, and later tries are AFTER_FAIL apart
UPLOAD_LAST = 6  # a day or so in all, long enough for a day's quota to come back; then it is given up
COMFY_WAIT = timedelta(days=1)  # how long a half-made video waits for ComfyUI to be started again
CUT_LAST = 3  # a render cut off this many times in a row is a failure: it may be what stops the service
BRIEF = "brief.md"


async def tell(s: Settings, text: str) -> None:
    """Text the owner. A failed text is not a failed video."""
    if notify.configured(s):
        try:
            await notify.send(s, text)
        except (notify.Unsent, notify.Refused):
            pass


def _flag(conn, key: str, on: bool) -> bool:
    """Set a flag; True only when it just went from off to on (so a problem is texted once, not every try)."""
    was = get_state(conn, key) == "1"
    set_state(conn, key, "1" if on else "0")
    return on and not was


async def _fail(s: Settings, conn, job: int, reason: str, step: str) -> None:
    conn.execute("UPDATE videos SET state='failed' WHERE id=?", (job,))
    set_state(conn, "video.failed_at", now())
    set_state(conn, "video.cut", "0")
    tries = conn.execute("SELECT tries FROM videos WHERE id=?", (job,)).fetchone()[0]
    audit(conn, "core", f"video.{step}", "failed", 1, job=job, reason=reason)
    shutil.rmtree(s.video_dir / "jobs" / str(job), ignore_errors=True)
    # texted once until an upload works again, but an owner who was told "I'll keep it" hears how it ended
    if _flag(conn, "video.failing", True) or tries > UPLOAD_TRIES:
        await tell(s, f"A video did not get made: {reason}.")


def _tidy(s: Settings, conn, video: int) -> None:
    """Delete a video's work files once no post for it is still waiting or running."""
    if not conn.execute(
        "SELECT 1 FROM posts WHERE video=? AND state IN ('waiting','posting')", (video,)
    ).fetchone():
        shutil.rmtree(crosspost.folder_of(s, video), ignore_errors=True)


async def _post_fail(s: Settings, conn, video: int, platform: str, reason: str) -> None:
    conn.execute(
        "UPDATE posts SET state='failed', at=? WHERE video=? AND platform=?", (now(), video, platform)
    )
    audit(conn, "core", "video.post", "failed", 1, job=video, platform=platform, reason=reason)
    if _flag(conn, f"post.failing.{platform}", True):  # reset by the next post to that platform that works
        await tell(s, f"The video did not reach {crosspost.NAMES[platform]}: {reason}.")
    _tidy(s, conn, video)


async def _crosspost(s: Settings, conn, transport, video: int | None = None) -> None:
    """Try each waiting post once. A post that failed stays waiting for the next tick, up to 3 tries."""
    rows = conn.execute(
        "SELECT video, platform, tries FROM posts WHERE state='waiting' AND (? IS NULL OR video=?)"
        " ORDER BY video, rowid",
        (video, video),
    ).fetchall()
    on = crosspost.enabled(s)  # still listed in CROSSPOST_TO and still set up
    public = youtube.privacy(s) == "public"
    for vid, platform, tries in rows:
        if is_halted(conn):  # "stop" can arrive during an earlier post; the rest wait, with no try spent
            return
        known = crosspost.platforms().get(platform)
        if known is None or platform not in on:  # dropped even while YouTube is not public
            await _post_fail(s, conn, vid, platform, "that platform is no longer switched on or set up")
            continue
        if not public:  # nothing goes public elsewhere while YouTube is not; the row and its files stay
            continue
        title, text = conn.execute("SELECT title, description FROM videos WHERE id=?", (vid,)).fetchone()
        path = crosspost.folder_of(s, vid) / "video.mp4"
        if not path.exists():
            await _post_fail(s, conn, vid, platform, "the video file is gone")
            continue
        # "posting" is written first, like "uploading": a post cut off by a restart is never retried blindly
        conn.execute(
            "UPDATE posts SET state='posting', tries=tries+1 WHERE video=? AND platform=?", (vid, platform)
        )
        try:
            post_id = await known[1](s, conn, path, title, text, transport=transport)
        except crosspost.MaybePosted as e:  # it may be up already, so a retry could post it twice
            await _post_fail(s, conn, vid, platform, str(e))
            continue
        except (oauth.Unreadable, OSError) as e:
            if is_halted(conn):  # nothing went out, so it waits with no try spent
                conn.execute(
                    "UPDATE posts SET state='waiting', tries=? WHERE video=? AND platform=?",
                    (tries, vid, platform),
                )
                return
            reason = str(e) if isinstance(e, oauth.Unreadable) else "the video file could not be read"
            audit(
                conn,
                "core",
                "video.post",
                "failed",
                1,
                job=vid,
                platform=platform,
                reason=reason,
                tries=tries + 1,
            )
            if tries + 1 >= UPLOAD_TRIES:
                await _post_fail(s, conn, vid, platform, reason)
            else:
                conn.execute("UPDATE posts SET state='waiting' WHERE video=? AND platform=?", (vid, platform))
            continue
        except Exception as e:  # type only: never the text
            await _post_fail(
                s, conn, vid, platform, f"an unexpected error ({type(e).__name__}), so check there"
            )
            continue
        conn.execute(
            "UPDATE posts SET state='posted', post_id=?, at=? WHERE video=? AND platform=?",
            (post_id, now(), vid, platform),
        )
        audit(conn, "core", "video.post", "posted", 1, job=vid, platform=platform)
        _flag(conn, f"post.failing.{platform}", False)
        await tell(s, f"The video is also on {crosspost.NAMES[platform]}.")
        _tidy(s, conn, vid)


async def _make(
    s: Settings, conn, job: int, brief: studio.Brief, angle: str, folder: Path, wait: bool, transport
) -> None:
    """Make one video. With `wait`, clips already made are kept for a ComfyUI that is not running yet."""

    def go_on() -> None:
        if is_halted(conn):
            raise comfy.Paused("I was stopped")

    models = await asyncio.to_thread(studio.ensure_models, s.video_dir / "models", s.models_dir)
    saved = (
        folder / "script.json"
    )  # there when a stop or a restart cut this video off: its clips are kept too
    mark = hashlib.sha256(repr(brief).encode()).hexdigest()
    try:
        text = saved.read_text("utf-8", errors="replace")
        if mark not in text:
            raise studio.Failed("the brief changed")
        script = studio.check_script(text, brief, angle)
    except (OSError, studio.Failed):  # a new video, or the brief it was written from has changed
        if folder.exists():
            shutil.rmtree(folder)  # an error ends this video: an old clip must not get into the new one
        folder.mkdir(parents=True)
        script = await studio.write_script(s, brief, angle, transport=transport)
        scenes = [{"narration": n, "picture": p} for n, p in script.scenes]
        saved.write_text(
            json.dumps(
                {"title": script.title, "description": script.description, "scenes": scenes, "brief": mark}
            ),
            "utf-8",
        )
    go_on()
    made = len(list(folder.glob("scene*.mp4")))
    if wait and s.ahmad_comfy_url and 0 < made < len(script.scenes) and not await comfy.awake(s, transport):
        raise comfy.Paused("ComfyUI is not running")
    # the voice first: a problem with it then shows before an hour of clips, not after
    lines = [n for n, _ in script.scenes]
    lengths = await asyncio.to_thread(studio.narrate, models, s.ahmad_voice, lines, folder / "voice.wav")
    go_on()
    moving = await comfy.clips(s, script, brief, folder, stop=lambda: is_halted(conn), transport=transport)
    if not moving:
        await studio.draw(s, script, brief, folder, stop=lambda: is_halted(conn), transport=transport)
    go_on()
    video = await asyncio.to_thread(studio.render, folder, lines, lengths)
    sha = await asyncio.to_thread(lambda: hashlib.sha256(video.read_bytes()).hexdigest())
    conn.execute(
        "UPDATE videos SET state='rendered', title=?, description=?, sha=? WHERE id=?",
        (script.title, studio.description(script, brief), sha, job),
    )
    set_state(conn, "video.cut", "0")
    audit(
        conn,
        "core",
        "video.make",
        "made",
        1,
        job=job,
        scenes=len(lines),
        seconds=round(sum(lengths)),
        moving=moving,
    )


async def _upload(s: Settings, conn, row, name: str, folder: Path, transport) -> None:
    job, title, text, sha, tries = row
    if conn.execute("SELECT 1 FROM videos WHERE sha=? AND state='uploaded'", (sha,)).fetchone():
        return await _fail(s, conn, job, "that exact video was already uploaded", "upload")
    # "uploading" is written first: if the service dies mid-upload the row is never retried blindly (the video
    # may already be on the channel), the next tick fails it and tells the owner to look
    conn.execute("UPDATE videos SET state='uploading', tries=tries+1 WHERE id=?", (job,))
    try:
        video_id = await youtube.upload(
            s, folder / "video.mp4", title, text, [name, "AI", "Shorts"], transport=transport
        )
    except crosspost.MaybePosted as e:  # it may be on the channel already, so a retry could upload it twice
        return await _fail(s, conn, job, str(e), "upload")
    except (oauth.Unreadable, OSError) as e:
        reason = str(e) if isinstance(e, oauth.Unreadable) else "the video file could not be read"
        audit(conn, "core", "video.upload", "failed", 1, job=job, reason=reason, tries=tries + 1)
        if tries + 1 >= UPLOAD_LAST:
            return await _fail(s, conn, job, reason, "upload")
        conn.execute("UPDATE videos SET state='rendered' WHERE id=?", (job,))
        if tries + 1 >= UPLOAD_TRIES:
            set_state(conn, "video.upload_after", now(AFTER_FAIL))
            if _flag(conn, "video.failing", True):
                await tell(s, f"A video is ready but did not go up: {reason}. I'll keep it and try later.")
        return
    except Exception as e:  # type only: never the text (it can hold an upload address)
        reason = f"an unexpected error ({type(e).__name__}), so check the channel"
        return await _fail(s, conn, job, reason, "upload")
    privacy = youtube.privacy(s)
    # crossposts start only once YouTube is public, so the first video is checked privately first
    ready = crosspost.enabled(s) if privacy == "public" else []
    # one transaction, so a stop in between cannot leave an uploaded video without its waiting posts
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE videos SET state='uploaded', youtube=?, uploaded=? WHERE id=?", (video_id, now(), job)
        )
        for platform in ready:  # the work files stay until every wanted post is done
            conn.execute(
                "INSERT OR IGNORE INTO posts(video, platform, state) VALUES (?,?,'waiting')", (job, platform)
            )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    audit(conn, "core", "video.upload", "uploaded", 1, job=job, video=video_id, privacy=privacy)
    _flag(conn, "video.failing", False)
    if privacy == "public":
        for platform in crosspost.wanted(s):  # a platform switched on but not set up is texted once
            if platform in ready:
                _flag(conn, f"post.unset.{platform}", False)
            elif _flag(conn, f"post.unset.{platform}", True):
                name = crosspost.NAMES[platform]
                await tell(s, f"{name} is switched on but not set up, so the video was not posted there.")
    _tidy(s, conn, job)  # Ahmad's own work files; the video is on YouTube now
    await tell(s, f"A new video is up ({privacy}): https://youtu.be/{video_id}")


async def tick(
    s: Settings, conn, *, transport: httpx.AsyncBaseTransport | None = None, _again: bool = False
) -> str:
    """One look at the factory. Returns a short word for what it did (tests read it)."""
    if not youtube.configured(s) or is_halted(conn):
        return "off"
    # one loop runs this, so an "uploading" row seen here belongs to a run that died
    for (job,) in conn.execute("SELECT id FROM videos WHERE state='uploading'").fetchall():
        await _fail(
            s, conn, job, "an upload was cut off, so check the channel before anything else", "upload"
        )
    for (job,) in conn.execute("SELECT id FROM videos WHERE state='making'").fetchall():
        if int(get_state(conn, "video.cut", "0")) >= CUT_LAST:  # else it is carried on with below
            await _fail(s, conn, job, "the service stopped in the middle of it again and again", "make")
    for vid, platform in conn.execute("SELECT video, platform FROM posts WHERE state='posting'").fetchall():
        name = crosspost.NAMES.get(platform, platform)
        await _post_fail(s, conn, vid, platform, f"a post was cut off, so check {name} before anything else")
    if not _again:  # the pass after a new render must not try the same waiting posts a second time
        await _crosspost(s, conn, transport)
    if is_halted(conn):  # "stop" arrived during those posts or this render: start no upload and no new video
        return "off"
    jobs = s.video_dir / "jobs"
    if row := conn.execute(
        "SELECT id, title, description, sha, tries FROM videos WHERE state='rendered' ORDER BY id LIMIT 1"
    ).fetchone():
        if get_state(conn, "video.upload_after") > now():
            return "waiting"
        brief = studio.parse_brief(_read(s))
        await _upload(s, conn, row, brief.name if brief else "Video", jobs / str(row[0]), transport)
        await _crosspost(s, conn, transport, video=row[0])
        return "upload"
    recent = [r[0] for r in conn.execute("SELECT state FROM videos ORDER BY id DESC LIMIT 3")]
    gap = PAUSE if len(recent) == 3 and set(recent) == {"failed"} else AFTER_FAIL
    if recent and recent[0] == "failed" and get_state(conn, "video.failed_at") > now(-gap):
        return "waiting"
    brief = studio.parse_brief(_read(s))
    if _flag(conn, "video.no_brief", brief is None):
        await tell(
            s, "I can't make videos yet: the brief file is missing or incomplete (spec/SPEC-uploads.md)."
        )
    if brief is None:
        return "no brief"
    if row := conn.execute("SELECT id, angle, created FROM videos WHERE state='making'").fetchone():
        job, n, created = row
    else:
        created = now()
        n = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] % len(brief.angles)
        set_state(conn, "video.cut", "0")  # a crash right after the last video was made can leave its count
        job = conn.execute(
            "INSERT INTO videos(created, angle, state) VALUES (?,?,'making')", (created, n)
        ).lastrowid
    set_state(conn, "video.cut", str(int(get_state(conn, "video.cut", "0")) + 1))  # 0 again once it ends
    try:
        angle, wait = brief.angles[n % len(brief.angles)], created > now(-COMFY_WAIT)
        await _make(s, conn, job, brief, angle, jobs / str(job), wait, transport)
    except (studio.Failed, OSError) as e:
        if is_halted(conn) or isinstance(e, comfy.Paused):
            set_state(conn, "video.cut", "0")
            return "off"  # the row stays "making", so a later pass carries on with it
        reason = str(e) if isinstance(e, studio.Failed) else "a file could not be written or read"
        await _fail(s, conn, job, reason, "make")
        return "failed"
    except Exception as e:  # one bad render must not stop the loop; the type is kept, the text is not
        await _fail(s, conn, job, f"an unexpected error ({type(e).__name__})", "make")
        return "failed"
    return await tick(s, conn, transport=transport, _again=True)


def settled(conn) -> bool:
    """Nothing is waiting for another try, so the next video can start at once."""
    return not conn.execute(
        "SELECT 1 FROM videos WHERE state='rendered' UNION ALL SELECT 1 FROM posts WHERE state='waiting'"
    ).fetchone()


def _read(s: Settings) -> str:
    try:
        return (s.video_dir / BRIEF).read_text("utf-8-sig", errors="replace")
    except OSError:
        return ""
