"""The video factory's loop (spec/SPEC-uploads.md, section 7): now and then make one video from the owner's
brief, upload it to the owner's YouTube channel, and text the owner the link. Every outside step is passed in
or reached through a fake-able module, so tests never touch the network, a voice or ffmpeg.

Rules kept here: nothing while halted; no video until the brief file exists and is complete; no limit on
videos a day but the platforms' own (owner, 2026-12-24); after a failed video a wait of 8 hours (24 after
three in a row); the same file is never uploaded twice; the owner is texted once per run of failures, with a
fixed reason and nothing else.

He learns which angles work: each public video's first week is read once, and the better an angle does, the
more often it is picked. Every third video still takes the next in turn, so none is dropped."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import shutil
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean, median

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
COMFY_TOLD = 3  # looks, 10 minutes apart, without a ComfyUI before the owner is told, once
BRIEF = "brief.md"
READ_AFTER = timedelta(days=12)  # a video's first week, plus the 3 days YouTube may take to count it
READ_LAST = timedelta(days=30)  # a video that could not be read by then is left out
FRESH = timedelta(days=60)  # older results say little about what works now
ENOUGH = 5  # results an angle needs before they count
READ_SECONDS = 120  # a slow reading waits for the next day, so it never holds up an upload for long


# how a text goes out: the server puts its own way here for the video loop, which remembers what was sent
SENDER: ContextVar[Callable[[Settings, str], Awaitable[int]] | None] = ContextVar("SENDER", default=None)


def _stopped(conn) -> bool:
    """ "Stop everything", or only "stop making videos": a half-made one is carried on with afterwards."""
    return is_halted(conn) or get_state(conn, "video.off") == "1"


async def tell(s: Settings, text: str) -> bool:
    """Text the owner; True when it went out. A failed text is not a failed video."""
    if notify.configured(s):
        try:
            await (SENDER.get() or notify.send)(s, text)
            return True
        except (notify.Unsent, notify.Refused):
            pass
    return False


def _keep(conn, text: str) -> None:
    """Something to tell the owner that must not be lost: _tell_kept sends it. Kept before the row is marked,
    so that a crash in between says it twice and not never."""
    set_state(conn, "video.unsaid", f"{get_state(conn, 'video.unsaid')}\n{text}".strip())


async def _tell_kept(s: Settings, conn) -> None:
    """What did not go out stays, for the next look at the factory."""
    lines = get_state(conn, "video.unsaid").splitlines()
    while lines:
        n = 1  # as many as fit in one text
        while n < len(lines) and len("\n".join(lines[: n + 1])) <= notify.MAX_TEXT:
            n += 1
        if not await tell(s, "\n".join(lines[:n])):
            return
        del lines[:n]
        set_state(conn, "video.unsaid", "\n".join(lines))


def _flag(conn, key: str, on: bool) -> bool:
    """Set a flag; True only when it just went from off to on (so a problem is texted once, not every try)."""
    was = get_state(conn, key) == "1"
    set_state(conn, key, "1" if on else "0")
    return on and not was


async def _fail(s: Settings, conn, job: int, reason: str, step: str, look: bool = False) -> None:
    """`look`: it may be public all the same and only the owner can check, so he is always told."""
    said = f"A video did not get made: {reason}."
    if look:
        _keep(conn, said)
    conn.execute("UPDATE videos SET state='failed' WHERE id=?", (job,))
    set_state(conn, "video.failed_at", now())
    set_state(conn, "video.cut", "0")
    tries = conn.execute("SELECT tries FROM videos WHERE id=?", (job,)).fetchone()[0]
    audit(conn, "core", f"video.{step}", "failed", 1, job=job, reason=reason)
    shutil.rmtree(s.video_dir / "jobs" / str(job), ignore_errors=True)
    # texted once until an upload works again, but an owner who was told "I'll keep it" hears how it ended
    first = _flag(conn, "video.failing", True)
    if look:
        await _tell_kept(s, conn)
    elif first or tries > UPLOAD_TRIES:
        await tell(s, said)


def _tidy(s: Settings, conn, video: int) -> None:
    """Delete a video's work files once no post for it is still waiting or running."""
    if not conn.execute(
        "SELECT 1 FROM posts WHERE video=? AND state IN ('waiting','posting')", (video,)
    ).fetchone():
        shutil.rmtree(crosspost.folder_of(s, video), ignore_errors=True)


async def _post_fail(s: Settings, conn, video: int, platform: str, reason: str, look: bool = False) -> None:
    said = f"The video did not reach {crosspost.NAMES[platform]}: {reason}."
    if look:
        _keep(conn, said)
    conn.execute(
        "UPDATE posts SET state='failed', at=? WHERE video=? AND platform=?", (now(), video, platform)
    )
    audit(conn, "core", "video.post", "failed", 1, job=video, platform=platform, reason=reason)
    # reset by the next post to that platform that works
    first = _flag(conn, f"post.failing.{platform}", True)
    if look:
        await _tell_kept(s, conn)
    elif first:
        await tell(s, said)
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
        if _stopped(conn):  # "stop" can arrive during an earlier post; the rest wait, with no try spent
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
            await _post_fail(s, conn, vid, platform, str(e), look=True)
            continue
        except (oauth.Unreadable, OSError) as e:
            if _stopped(conn):  # nothing went out, so it waits with no try spent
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
                s, conn, vid, platform, f"an unexpected error ({type(e).__name__}), so check there", look=True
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


def _scores(conn, angles: tuple[str, ...]) -> dict[str, float]:
    """How well each angle with enough results does: the middle one of its videos' views times share watched
    (the middle, so one lucky video does not decide)."""
    found: dict[str, list[float]] = {}
    for about, score in conn.execute(
        "SELECT about, views * watched FROM videos WHERE views IS NOT NULL AND uploaded > ?", (now(-FRESH),)
    ):
        found.setdefault(about, []).append(score)
    return {a: median(found[a]) for a in angles if len(found.get(a, ())) >= ENOUGH}


def _pick(conn, angles: tuple[str, ...]) -> int:
    """The place of the next video's angle in the brief."""
    made = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
    scores = _scores(conn, angles)
    if not any(scores.values()):
        return made % len(angles)
    if made % 3 == 0:
        return made // 3 % len(angles)
    usual = mean(scores.values())  # an angle without enough results yet is taken as an average one
    weights = [scores.get(a, usual) for a in angles]
    return random.choices(range(len(angles)), weights)[0]  # noqa: S311  (not a secret)


async def _learn(s: Settings, conn, transport) -> None:
    """Once a day, read how the videos that are old enough did. A problem here never stops the factory."""
    if get_state(conn, "video.read_at") > now(-timedelta(days=1)):
        return
    due = conn.execute(
        "SELECT id, youtube, uploaded FROM videos WHERE state='uploaded' AND public=1 AND views IS NULL"
        " AND uploaded > ? AND uploaded < ? ORDER BY id LIMIT 100",
        (now(-READ_LAST), now(-READ_AFTER)),
    ).fetchall()
    if not due:
        return
    set_state(conn, "video.read_at", now())
    end = time.monotonic() + READ_SECONDS
    try:
        found = await youtube.results(
            s,
            [(r["youtube"], datetime.fromisoformat(r["uploaded"])) for r in due],
            stop=lambda: _stopped(conn) or time.monotonic() > end,
            transport=transport,
        )
    except Exception as e:  # type only, unless it is a fixed reason
        reason = str(e) if isinstance(e, oauth.Unreadable) else f"an unexpected error ({type(e).__name__})"
        audit(conn, "core", "video.learn", "failed", 1, reason=reason)
        if isinstance(e, youtube.NotAllowed) and get_state(conn, "video.unread") != "1":
            # marked only when the text went out: nothing but the fix it asks for would clear the mark
            _flag(
                conn, "video.unread", await tell(s, f"I can't see how your videos do. To fix it, {reason}.")
            )
        return
    if found:
        _flag(conn, "video.unread", False)
    for r in due:
        if r["youtube"] in found:
            conn.execute("UPDATE videos SET views=?, watched=? WHERE id=?", (*found[r["youtube"]], r["id"]))
    audit(conn, "core", "video.learn", "read", 1, videos=len(found), asked=len(due))
    if found and not _stopped(conn) and get_state(conn, "video.told_at") < now(-timedelta(days=7)):
        if await tell(s, _summary(s, conn)):
            set_state(conn, "video.told_at", now())


def _summary(s: Settings, conn) -> str:
    n, views = conn.execute(
        "SELECT COUNT(*), SUM(views) FROM videos WHERE views IS NOT NULL AND uploaded > ?",
        (now(-READ_LAST - timedelta(days=1)),),
    ).fetchone()
    text = f"How your videos do: the last {n} I could check got {views:,} views in their first week."
    brief = studio.parse_brief(_read(s))
    scores = _scores(conn, brief.angles) if brief else {}
    if len(set(scores.values())) > 1:
        best, worst = max(scores, key=scores.get), min(scores, key=scores.get)
        text += f' "{best[:80]}" works best, so I make more of those. "{worst[:80]}" works least.'
    return text


async def _make(
    s: Settings, conn, job: int, brief: studio.Brief, angle: str, folder: Path, wait: bool, transport
) -> None:
    """Make one video. With `wait`, clips already made are kept for a ComfyUI that is not running yet."""

    def go_on() -> None:
        if _stopped(conn):
            raise comfy.Paused("I was stopped")

    models = await asyncio.to_thread(studio.ensure_models, s.video_dir / "models", s.models_dir)
    saved = (
        folder / "script.json"
    )  # there when a stop or a restart cut this video off: its clips are kept too
    # not the other angles: one more in the list must not throw away the clips of a video being made
    mark = hashlib.sha256(f"{brief_mark(brief)} {angle}".encode()).hexdigest()
    try:
        text = saved.read_text("utf-8", errors="replace")
        # a video begun before 2026-12-27 has the mark of the whole brief, perhaps before Ahmad added an angle
        n = len(brief.angles)
        olds = (repr(replace(brief, angles=brief.angles[:i])) for i in range(1, n + 1))
        if not any(m in text for m in (mark, *(hashlib.sha256(x.encode()).hexdigest() for x in olds))):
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
    moving = await comfy.clips(s, script, brief, folder, stop=lambda: _stopped(conn), transport=transport)
    if not moving:
        await studio.draw(s, script, brief, folder, stop=lambda: _stopped(conn), transport=transport)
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
        return await _fail(s, conn, job, str(e), "upload", look=True)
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
        return await _fail(s, conn, job, reason, "upload", look=True)
    privacy = youtube.privacy(s)
    # crossposts start only once YouTube is public, so the first video is checked privately first
    ready = crosspost.enabled(s) if privacy == "public" else []
    # one transaction, so a stop in between cannot leave an uploaded video without its waiting posts
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE videos SET state='uploaded', youtube=?, uploaded=?, public=? WHERE id=?",
            (video_id, now(), privacy == "public", job),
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


def _just_failed(conn) -> bool:
    recent = [r[0] for r in conn.execute("SELECT state FROM videos ORDER BY id DESC LIMIT 3")]
    gap = PAUSE if len(recent) == 3 and set(recent) == {"failed"} else AFTER_FAIL
    return bool(recent) and recent[0] == "failed" and get_state(conn, "video.failed_at") > now(-gap)


async def tick(
    s: Settings,
    conn,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    make: bool = True,
    _again: bool = False,
) -> str:
    """One look at the factory. Returns a short word for what it did (tests read it). Without `make` a
    video waits, for a day at most: ComfyUI could not be started."""
    if not youtube.configured(s) or is_halted(conn):
        return "off"
    await _tell_kept(s, conn)
    # one loop runs this, so an "uploading" row seen here belongs to a run that died
    for (job,) in conn.execute("SELECT id FROM videos WHERE state='uploading'").fetchall():
        reason = "an upload was cut off, so check the channel before anything else"
        await _fail(s, conn, job, reason, "upload", look=True)
    for (job,) in conn.execute("SELECT id FROM videos WHERE state='making'").fetchall():
        if int(get_state(conn, "video.cut", "0")) >= CUT_LAST:  # else it is carried on with below
            await _fail(s, conn, job, "the service stopped in the middle of it again and again", "make")
    for vid, platform in conn.execute("SELECT video, platform FROM posts WHERE state='posting'").fetchall():
        name = crosspost.NAMES.get(platform, platform)
        reason = f"a post was cut off, so check {name} before anything else"
        await _post_fail(s, conn, vid, platform, reason, look=True)
    if _stopped(conn):  # what the owner has to check is told all the same
        return "off"
    if not _again:  # the pass after a new render must not try the same waiting posts a second time
        await _learn(s, conn, transport)
        await _crosspost(s, conn, transport)
    if _stopped(conn):  # "stop" arrived during those posts or this render: start no upload and no new video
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
    if _just_failed(conn):
        return "waiting"
    waits = 0 if make else int(get_state(conn, "video.comfy_waits", "0")) + 1
    set_state(conn, "video.comfy_waits", str(waits))
    if waits == COMFY_TOLD:
        _keep(conn, "A video is waiting: ComfyUI isn't running on the laptop, and I couldn't start it.")
        await _tell_kept(s, conn)
    # one that has waited for a day goes on without it, as pictures
    old = conn.execute("SELECT 1 FROM videos WHERE state='making' AND created <= ?", (now(-COMFY_WAIT),))
    if not make and not old.fetchone():
        return "waiting"
    brief = studio.parse_brief(_read(s))
    if _flag(conn, "video.no_brief", brief is None):
        await tell(
            s,
            "I can't make videos yet: I have no brief. Say \"make videos for Laree\" and I'll write it.",
        )
    if brief is None:
        return "no brief"
    if row := conn.execute("SELECT id, angle, about, created FROM videos WHERE state='making'").fetchone():
        job, n, about, created = row
    else:
        created, about, n = now(), "", _pick(conn, brief.angles)
        set_state(conn, "video.cut", "0")  # a crash right after the last video was made can leave its count
        job = conn.execute(
            "INSERT INTO videos(created, angle, state) VALUES (?,?,'making')", (created, n)
        ).lastrowid
    angle = about if about in brief.angles else brief.angles[n % len(brief.angles)]
    conn.execute("UPDATE videos SET about=? WHERE id=?", (angle, job))  # its place changes with the brief
    set_state(conn, "video.cut", str(int(get_state(conn, "video.cut", "0")) + 1))  # 0 again once it ends
    try:
        await _make(s, conn, job, brief, angle, jobs / str(job), created > now(-COMFY_WAIT), transport)
    except (studio.Failed, OSError) as e:
        if _stopped(conn) or isinstance(e, comfy.Paused):
            set_state(conn, "video.cut", "0")
            return "off"  # the row stays "making", so a later pass carries on with it
        reason = str(e) if isinstance(e, studio.Failed) else "a file could not be written or read"
        await _fail(s, conn, job, reason, "make")
        return "failed"
    except Exception as e:  # one bad render must not stop the loop; the type is kept, the text is not
        await _fail(s, conn, job, f"an unexpected error ({type(e).__name__})", "make")
        return "failed"
    return await tick(s, conn, transport=transport, _again=True)


def results(conn, brief: studio.Brief) -> str:
    """Each angle of the brief with how it does, for whoever thinks up the next one."""
    scores = _scores(conn, brief.angles)
    usual = mean(scores.values()) if scores else 0
    word = {
        a: "does well" if x > usual else "does poorly" if x < usual else "average" for a, x in scores.items()
    }
    return "\n".join(f"- {a} ({word.get(a, 'no results yet')})" for a in brief.angles)


def brief_mark(brief: studio.Brief) -> str:
    """What names this brief whatever its list of angles is."""
    return hashlib.sha256(repr(replace(brief, angles=())).encode()).hexdigest()


def change_angle(s: Settings, angle: str, add: bool = True, mark: str | None = None) -> None:
    """Add an angle to the owner's brief, or take that one out again. `mark` names the brief that the owner
    said yes to an angle for. Every other byte stays. Raises studio.Failed or OSError."""
    path = s.video_dir / BRIEF
    # as bytes, and letters saved by an older Windows program go back as they were
    raw = path.read_bytes()
    brief = studio.parse_brief(raw.decode("utf-8-sig", errors="replace"))  # as it was read for the idea
    text = raw.decode("utf-8", errors="surrogateescape")
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    text = text.removeprefix(bom)
    if add and brief and angle in brief.angles:
        raise studio.Failed("that idea is already in it")
    if mark and brief and brief_mark(brief) != mark:
        raise studio.Failed("it has changed since I suggested that idea")
    new = (studio.with_angle if add else studio.without_angle)(text, angle)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes((bom + new).encode("utf-8", errors="surrogateescape"))
    if path.read_bytes() != raw:
        return change_angle(s, angle, add, mark)  # the owner saved it just now: again, from what is there
    os.replace(tmp, path)


async def needs_comfy(s: Settings, conn) -> bool:
    """Whether there is a video to make, and the ComfyUI that draws it is not running."""
    ready = s.ahmad_comfy_url and youtube.configured(s) and not _stopped(conn)
    if not ready or _just_failed(conn) or not studio.parse_brief(_read(s)):
        return False
    if conn.execute("SELECT 1 FROM videos WHERE state='rendered'").fetchone():  # that one only has to go up
        return False
    return not await comfy.awake(s)


def raw_brief(s: Settings) -> str | None:
    """The brief file exactly as it is, None when there is none. Raises OSError."""
    try:
        return (s.video_dir / BRIEF).read_bytes().decode("utf-8", errors="surrogateescape")
    except FileNotFoundError:
        return None


def save_brief(s: Settings, new: str | None, old: str | None) -> None:
    """Put `new` in place of `old` (None: no file). Raises studio.Failed when the file is no longer `old`."""
    if raw_brief(s) != old:
        raise studio.Failed("it has changed since")
    path = s.video_dir / BRIEF
    if new is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(new.encode("utf-8", errors="surrogateescape"))
    os.replace(tmp, path)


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
