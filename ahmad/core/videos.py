"""The video factory's loop (spec/SPEC-uploads.md, section 7): now and then make one video from the owner's
brief, upload it to the owner's YouTube channel, and text the owner the link. Every outside step is passed in
or reached through a fake-able module, so tests never touch the network, a voice or ffmpeg.

Rules kept here: nothing while halted; no video until the brief file exists and is complete; at most 3
uploads a day and a new video only every 8 hours (every 24 after three failures in a row); the same file is
never uploaded twice; the owner is texted once per run of failures, with a fixed reason and nothing else."""

from __future__ import annotations

import asyncio
import hashlib
import shutil
from datetime import timedelta
from pathlib import Path

import httpx

from ahmad.core import notify, oauth, studio, youtube
from ahmad.core.config import Settings
from ahmad.core.store import audit, get_state, is_halted, now, set_state

EVERY = timedelta(hours=8)  # a new video no sooner than this after the last one began
PAUSE = timedelta(hours=24)  # ... and this long after three failures in a row
MAX_PER_DAY = 3
UPLOAD_TRIES = 3
STUCK = timedelta(hours=2)  # a job still "making" after this died with the service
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
    audit(conn, "core", f"video.{step}", "failed", 1, job=job, reason=reason)
    shutil.rmtree(s.video_dir / "jobs" / str(job), ignore_errors=True)
    if _flag(conn, "video.failing", True):  # reset by the next upload that works
        await tell(s, f"A video did not get made: {reason}.")


async def _make(
    s: Settings, conn, job: int, brief: studio.Brief, angle: str, folder: Path, transport
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    models = await asyncio.to_thread(studio.ensure_models, s.video_dir / "models", s.models_dir)
    script = await studio.write_script(s, brief, angle, transport=transport)
    await studio.draw(s, script, brief, folder, transport=transport)
    lines = [n for n, _ in script.scenes]
    lengths = await asyncio.to_thread(studio.narrate, models, s.ahmad_voice, lines, folder / "voice.wav")
    video = await asyncio.to_thread(studio.render, folder, lines, lengths)
    sha = await asyncio.to_thread(lambda: hashlib.sha256(video.read_bytes()).hexdigest())
    conn.execute(
        "UPDATE videos SET state='rendered', title=?, description=?, sha=? WHERE id=?",
        (script.title, studio.description(script, brief), sha, job),
    )
    audit(conn, "core", "video.make", "made", 1, job=job, scenes=len(lines), seconds=round(sum(lengths)))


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
    except (oauth.Unreadable, OSError) as e:
        reason = str(e) if isinstance(e, oauth.Unreadable) else "the video file could not be read"
        audit(conn, "core", "video.upload", "failed", 1, job=job, reason=reason, tries=tries + 1)
        if tries + 1 >= UPLOAD_TRIES:
            return await _fail(s, conn, job, reason, "upload")
        conn.execute("UPDATE videos SET state='rendered' WHERE id=?", (job,))
        return
    except Exception as e:  # type only: never the text (it can hold an upload address)
        reason = f"an unexpected error ({type(e).__name__}), so check the channel"
        return await _fail(s, conn, job, reason, "upload")
    conn.execute(
        "UPDATE videos SET state='uploaded', youtube=?, uploaded=? WHERE id=?", (video_id, now(), job)
    )
    audit(conn, "core", "video.upload", "uploaded", 1, job=job, video=video_id, privacy=youtube.privacy(s))
    _flag(conn, "video.failing", False)
    shutil.rmtree(folder, ignore_errors=True)  # Ahmad's own work files; the video is on YouTube now
    await tell(s, f"A new video is up ({youtube.privacy(s)}): https://youtu.be/{video_id}")


async def tick(s: Settings, conn, *, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """One look at the factory. Returns a short word for what it did (tests read it)."""
    if not youtube.configured(s) or is_halted(conn):
        return "off"
    # one loop runs this, so an "uploading" row seen here belongs to a run that died
    for (job,) in conn.execute("SELECT id FROM videos WHERE state='uploading'").fetchall():
        await _fail(
            s, conn, job, "an upload was cut off, so check the channel before anything else", "upload"
        )
    for (job,) in conn.execute(
        "SELECT id FROM videos WHERE state='making' AND created < ?", (now(-STUCK),)
    ).fetchall():
        await _fail(s, conn, job, "a video job died with the service", "make")
    jobs = s.video_dir / "jobs"
    if row := conn.execute(
        "SELECT id, title, description, sha, tries FROM videos WHERE state='rendered' ORDER BY id LIMIT 1"
    ).fetchone():
        brief = studio.parse_brief(_read(s))
        await _upload(s, conn, row, brief.name if brief else "Video", jobs / str(row[0]), transport)
        return "upload"
    if conn.execute("SELECT 1 FROM videos WHERE state='making'").fetchone():
        return "busy"
    last = conn.execute("SELECT MAX(created) FROM videos").fetchone()[0]
    recent = [r[0] for r in conn.execute("SELECT state FROM videos ORDER BY id DESC LIMIT 3")]
    gap = PAUSE if len(recent) == 3 and set(recent) == {"failed"} else EVERY
    day = conn.execute(
        "SELECT COUNT(*) FROM videos WHERE uploaded > ?", (now(-timedelta(days=1)),)
    ).fetchone()[0]
    if day >= MAX_PER_DAY or (last and last > now(-gap)):
        return "waiting"
    brief = studio.parse_brief(_read(s))
    if _flag(conn, "video.no_brief", brief is None):
        await tell(
            s, "I can't make videos yet: the brief file is missing or incomplete (spec/SPEC-uploads.md)."
        )
    if brief is None:
        return "no brief"
    n = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
    job = conn.execute(
        "INSERT INTO videos(created, angle, state) VALUES (?,?,'making')", (now(), n % len(brief.angles))
    ).lastrowid
    try:
        await _make(s, conn, job, brief, brief.angles[n % len(brief.angles)], jobs / str(job), transport)
    except (studio.Failed, OSError) as e:
        reason = str(e) if isinstance(e, studio.Failed) else "a file could not be written or read"
        await _fail(s, conn, job, reason, "make")
        return "failed"
    except Exception as e:  # one bad render must not stop the loop; the type is kept, the text is not
        await _fail(s, conn, job, f"an unexpected error ({type(e).__name__})", "make")
        return "failed"
    return await tick(s, conn, transport=transport)


def _read(s: Settings) -> str:
    try:
        return (s.video_dir / BRIEF).read_text("utf-8-sig", errors="replace")
    except OSError:
        return ""
