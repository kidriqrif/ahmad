"""Make one short vertical video (spec/SPEC-uploads.md, section 7): a script written from the owner's brief,
pictures from NVIDIA's free image models, the owner's own Kokoro voice, burned-in captions, and ffmpeg to join
them. Nothing here uploads or decides when to make a video (videos.py does). Nothing is logged or kept in an
error except fixed reasons, so a prompt, a script or a key never reaches a log."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
import wave
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx

from ahmad.core.config import Settings

WIDTH, HEIGHT, FPS = 1080, 1920, 30
PAD = 0.45  # seconds of quiet after each scene's narration
MIN_SCENES, MAX_SCENES = 3, 7
MAX_NARRATION, MAX_TOTAL = 200, 1000  # characters: about 60 seconds spoken, the longest a Short may be
BELOW_NORMAL = 0x00004000  # Windows: the render never slows the owner's own work
RENDER_TIMEOUT = 900  # seconds, for each ffmpeg run
# the two files the voice needs, by SHA-256: a model file is used only if it is exactly the one checked
MODEL_FILES = {
    "kokoro-v1.0.int8.onnx": "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
PICTURE_RULES = "no text, no letters, no logos, no watermark, no real people, no faces"
NEGATIVE = "text, letters, logo, watermark, face, person, hands, blurry, low quality"
_DIGITS = re.compile(r"\d+")
_MARKUP = re.compile(r"[<>*#_`\[\]{}\\]|https?:|www\.", re.IGNORECASE)


class Failed(Exception):
    """A step did not work. The message is a fixed short reason: never a prompt, a script or server text."""


@dataclass(frozen=True)
class Brief:
    name: str
    url: str
    what: str
    allowed: tuple[str, ...]
    never: tuple[str, ...]
    angles: tuple[str, ...]
    style: str


@dataclass(frozen=True)
class Script:
    title: str
    description: str
    scenes: tuple[tuple[str, str], ...]  # (what is said, what the picture shows)


def parse_brief(text: str) -> Brief | None:
    """The owner's brief file, or None while it is missing a part: `# Name`, then `## URL`, `## What it is`,
    `## Allowed claims` (a list), `## Never say` (a list), `## Angles` (a list) and optionally `## Style`."""
    if "REPLACE" in text:  # the template's placeholders were not all filled in
        return None
    parts: dict[str, list[str]] = {}
    here = "name"
    for line in text.splitlines():
        if m := re.match(r"\s*#{1,2}\s+(.*?)\s*$", line):
            heading = m.group(1).casefold()
            if line.lstrip().startswith("# ") and not line.lstrip().startswith("##"):
                parts["name"] = [m.group(1)]
                here = "name"
            else:
                here = heading
                parts.setdefault(here, [])
        elif here != "name":
            parts.setdefault(here, []).append(line)

    def block(name: str) -> str:
        return " ".join(x.strip() for x in parts.get(name, []) if x.strip())

    def items(name: str) -> tuple[str, ...]:
        return tuple(
            m.group(1).strip()
            for x in parts.get(name, [])
            if (m := re.match(r"\s*[-*]\s+(.+)", x)) and m.group(1).strip()
        )

    brief = Brief(
        name=block("name"),
        url=block("url"),
        what=block("what it is"),
        allowed=items("allowed claims"),
        never=items("never say"),
        angles=items("angles"),
        style=block("style"),
    )
    if not (
        brief.name and brief.url.startswith("https://") and brief.what and brief.allowed and brief.angles
    ):
        return None
    return brief


def _angle_lines(lines: list[str]) -> list[int]:
    """Where the bullets of the `## Angles` list stand."""
    here, found = False, []
    for i, line in enumerate(lines):
        if m := re.match(r"\s*#{1,2}\s+(.*?)\s*$", line):
            here = m.group(1).casefold() == "angles"
        elif here and re.match(r"\s*[-*]\s+\S", line):
            found.append(i)
    return found


def with_angle(text: str, angle: str) -> str:
    """The brief file's text with one more angle at the end of its list, the rest as the owner wrote it."""
    lines, before = text.splitlines(keepends=True), parse_brief(text)
    at = _angle_lines(lines)
    if before is None or not at:
        raise Failed("the brief is missing or incomplete")
    last = at[-1]
    while last + 1 < len(lines) and lines[last + 1].strip() and not lines[last + 1].lstrip().startswith("#"):
        last += 1  # the owner's last angle goes on over the next line
    end = lines[0][len(lines[0].rstrip("\r\n")) :]  # the file's own line ending
    if lines[last].endswith(("\r", "\n")):
        lines.insert(last + 1, f"- {angle}{end}")
    else:  # the file ends right here, with no line ending
        lines.append(f"{end}- {angle}")
    new = "".join(lines)
    if parse_brief(new) != replace(before, angles=(*before.angles, angle)):
        raise Failed("the brief could not be changed safely")
    return new


def without_angle(text: str, angle: str) -> str:
    """The brief file's text without an angle that `with_angle` put there. Only its list of angles is looked
    at: the owner can have moved the line to what must never be said."""
    lines, before = text.splitlines(keepends=True), parse_brief(text)
    at = [i for i in _angle_lines(lines) if lines[i].rstrip("\r\n") == f"- {angle}"]
    if before is None or len(at) != 1:
        raise Failed("that idea has been changed since")
    if len(before.angles) == 1:
        raise Failed("it is the only idea left")
    if not lines[at[0]].endswith(("\r", "\n")):
        lines[at[0] - 1] = lines[at[0] - 1].rstrip("\r\n")
    del lines[at[0]]
    new = "".join(lines)
    if parse_brief(new) != replace(before, angles=tuple(x for x in before.angles if x != angle)):
        raise Failed("that idea has been changed since")
    return new


SYSTEM = """You write the script for a short vertical video that promotes the web app {name} ({url}). \
It is a faceless video: a voice reads the narration over pictures.
What it is: {what}
You may state only these facts about it:
{allowed}
Never say or hint at: {never}
Do not invent numbers, prices, ratings, awards, user counts, quotes or results. Plain spoken English, \
no hashtags, no emoji, no web addresses, no markdown.
Reply with JSON only, in this shape: {{"title": "under 70 characters", "description": "one or two \
sentences", "scenes": [{{"narration": "one or two short sentences", "picture": "what the picture \
shows"}}]}}
Write {low} to {high} scenes. Each narration is under 150 characters. The first scene is a hook that makes \
someone keep watching, and the last invites them to try {name}. Each picture is a calm, simple scene or \
object, never text, never a person's face."""


def script_prompt(brief: Brief, angle: str) -> tuple[str, str]:
    system = SYSTEM.format(
        name=brief.name,
        url=brief.url,
        what=brief.what,
        allowed="\n".join(f"- {a}" for a in brief.allowed),
        never="; ".join(brief.never) or "anything the facts above do not say",
        low=4,
        high=6,
    )
    return system, f"The angle of this video: {angle}"


def check_script(raw: str, brief: Brief, angle: str) -> Script:
    """Parse and vet what the model wrote. Raises Failed: a bad script is thrown away, never fixed up."""
    start, end = raw.find("{"), raw.rfind("}")
    try:
        data = json.loads(raw[start : end + 1])
        title, blurb, scenes = data["title"], data["description"], data["scenes"]
        pairs = tuple((str(x["narration"]).strip(), str(x["picture"]).strip()) for x in scenes)
    except (ValueError, KeyError, TypeError):
        raise Failed("the script was not in the expected shape") from None
    if not (isinstance(title, str) and isinstance(blurb, str) and MIN_SCENES <= len(pairs) <= MAX_SCENES):
        raise Failed("the script had the wrong number of scenes")
    spoken = [title, blurb, *(n for n, _ in pairs)]
    if any(_MARKUP.search(t) for t in spoken):
        raise Failed("the script had markup or a web address in it")
    if not all(10 <= len(n) <= MAX_NARRATION and 5 <= len(p) <= 300 for n, p in pairs):
        raise Failed("a scene was too short or too long")
    if sum(len(n) for n, _ in pairs) > MAX_TOTAL or not 3 <= len(title) <= 100 or len(blurb) > 400:
        raise Failed("the script was too long")
    alltext = " ".join(spoken).casefold()
    if any(bad.casefold() in alltext for bad in brief.never):
        raise Failed("the script said something the brief forbids")
    known = set(_DIGITS.findall(" ".join([brief.name, brief.what, *brief.allowed, angle])))
    if any(d not in known for d in _DIGITS.findall(alltext)):
        raise Failed("the script used a number the brief does not hold")
    return Script(title.strip(), blurb.strip(), pairs)


def description(script: Script, brief: Brief) -> str:
    return f"{script.description}\n\nTry {brief.name}: {brief.url}\n\nMade with AI. #Shorts"


async def write_script(
    s: Settings, brief: Brief, angle: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> Script:
    """Ask the owner's free NVIDIA chat model, up to three times, until a script passes the checks."""
    if s.nvidia_api_key is None:
        raise Failed("no NVIDIA key")
    system, user = script_prompt(brief, angle)
    body = {
        "model": s.ahmad_nim_model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "max_tokens": 1500,
        "temperature": 0.8,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    headers = {"Authorization": f"Bearer {s.nvidia_api_key.get_secret_value()}"}
    reason = "no script"
    async with httpx.AsyncClient(timeout=90, transport=transport) as client:
        for _ in range(3):
            try:
                r = await client.post(f"{s.ahmad_nim_url}/chat/completions", json=body, headers=headers)
                r.raise_for_status()
                return check_script(r.json()["choices"][0]["message"]["content"] or "", brief, angle)
            except Failed as e:
                reason = str(e)
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
                reason = "the chat model did not answer"
    raise Failed(reason)


# --- pictures -----------------------------------------------------------------------------------------


def _image_in(body: Any) -> bytes | None:
    """The picture in an NVIDIA answer, whichever of the known shapes it comes in; None if it is not one."""
    found: Any = None
    if isinstance(body, dict):
        art = body.get("artifacts")
        # a refused prompt comes back as HTTP 200 with a black picture (seen live, 2026-12-22)
        if isinstance(art, list) and art and isinstance(art[0], dict):
            if art[0].get("finishReason") in ("CONTENT_FILTERED", "ERROR"):
                return None
        for get in (
            lambda b: b["image"],
            lambda b: b["artifacts"][0]["base64"],
            lambda b: b["data"][0]["b64_json"],
            lambda b: b["images"][0],
        ):
            try:
                found = get(body)
                break
            except (KeyError, IndexError, TypeError):
                continue
    if not isinstance(found, str):
        return None
    try:
        data = base64.b64decode(found.split(",", 1)[-1], validate=True)
    except ValueError:
        return None
    ok = data[:4] == b"\x89PNG" or data[:2] == b"\xff\xd8" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    return data if ok and len(data) > 1000 else None


def _picture_body(model: str, prompt: str, seed: int) -> dict[str, Any]:
    if "stable-diffusion" in model:
        return {
            "prompt": prompt,
            "negative_prompt": NEGATIVE,
            "aspect_ratio": "9:16",
            "cfg_scale": 5,
            "steps": 28,
            "seed": seed,
        }
    return {"prompt": prompt, "width": 752, "height": 1392, "steps": 4, "seed": seed}  # FLUX: 9:16 is cropped


async def picture(
    s: Settings,
    client: httpx.AsyncClient,
    prompt: str,
    seed: int,
    style: str,
) -> bytes:
    """One picture. Tries the configured model, then the other one if that is refused."""
    if s.nvidia_api_key is None:
        raise Failed("no NVIDIA key")
    headers = {"Authorization": f"Bearer {s.nvidia_api_key.get_secret_value()}", "Accept": "application/json"}
    text = f"{prompt}. {style or 'clean modern illustration, soft light, calm colours'}. {PICTURE_RULES}"
    models = [
        s.ahmad_image_model,
        *(
            m
            for m in ("black-forest-labs/flux.2-klein-4b", "stabilityai/stable-diffusion-3-medium")
            if m != s.ahmad_image_model
        ),
    ]
    for model in models:
        try:
            r = await client.post(
                f"{s.ahmad_image_url.rstrip('/')}/{model}",
                json=_picture_body(model, text, seed),
                headers=headers,
            )
        except httpx.HTTPError:
            continue
        if r.status_code == 200:
            try:
                data = _image_in(r.json())
            except ValueError:
                data = None
            if data:
                return data
        elif r.status_code in (429, 500, 502, 503, 504):
            raise Failed("the image service is busy")
    raise Failed("no picture came back")


def seed_of(script: Script) -> int:
    return int.from_bytes(hashlib.sha256(script.title.encode()).digest()[:3], "big")


async def draw(
    s: Settings,
    script: Script,
    brief: Brief,
    folder: Path,
    *,
    stop: Callable[[], bool] = lambda: False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[Path]:
    """Save one picture file per scene in folder. Raises Failed when `stop()` says so."""
    seed = seed_of(script)
    files = []
    async with httpx.AsyncClient(timeout=120, transport=transport) as client:
        for i, (_, shows) in enumerate(script.scenes):
            if stop():
                raise Failed("I was stopped")
            path = folder / f"scene{i}.img"
            path.write_bytes(await picture(s, client, shows, seed + i, brief.style))
            files.append(path)
    return files


# --- voice, captions, render --------------------------------------------------------------------------


def ensure_models(source: Path, target: Path, files: dict[str, str] | None = None) -> Path:
    """Copy the model files from the shared folder into core's own, but only if they match their hash.
    `files` maps each file name to its SHA-256 and is the two voice files when not given (the speech models of
    two-way calls pass their own). Returns the folder core loads them from (the owner's side can no longer
    change what core loads)."""
    # None instead of `files=MODEL_FILES`: a default is fixed when the function is defined, and tests (and
    # any later change of the table) replace studio.MODEL_FILES afterwards
    files = MODEL_FILES if files is None else files
    target.mkdir(parents=True, exist_ok=True)
    for name, want in files.items():
        if (target / name).exists() and _sha(target / name) == want:
            continue
        if not (source / name).exists() or _sha(source / name) != want:
            raise Failed("the voice files are missing or are not the expected ones")
        part = target / (name + ".part")  # check the copy itself: the source could change after it was hashed
        try:
            shutil.copyfile(source / name, part)
            if _sha(part) != want:
                raise Failed("the voice files are missing or are not the expected ones")
            part.replace(target / name)
        except BaseException:
            part.unlink(missing_ok=True)  # a full disk must not keep half a model as well
            raise
    return target


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def narrate(models: Path, voice: str, lines: list[str], out: Path) -> list[float]:
    """Read each line aloud with Kokoro into one WAV file (24 kHz). Returns each scene's length in seconds."""
    import numpy as np
    from kokoro_onnx import Kokoro

    kokoro = Kokoro(str(models / "kokoro-v1.0.int8.onnx"), str(models / "voices-v1.0.bin"))
    rate, parts, lengths = 24000, [], []
    for text in lines:
        samples, got = kokoro.create(text, voice=voice, lang="en-us", speed=1.0)
        if got != rate:
            raise Failed("the voice made an unexpected sample rate")
        quiet = np.zeros(int(PAD * rate), dtype=np.float32)
        parts.append(np.concatenate([samples.astype(np.float32), quiet]))
        lengths.append(len(parts[-1]) / rate)
    pcm = (np.clip(np.concatenate(parts), -1, 1) * 32767).astype(np.int16)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return lengths


def _stamp(t: float) -> str:
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def captions(lines: list[str], lengths: list[float]) -> str:
    """An ASS subtitle file: each scene's words in short bursts of five, spread evenly over the scene."""
    out = [
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n",
        "[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
        "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,"
        "MarginL,MarginR,MarginV,Encoding\n"
        "Style: Default,Arial,78,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,2,"
        "70,70,420,1\n",
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]
    start = 0.0
    for text, length in zip(lines, lengths, strict=True):
        words = re.sub(r"[{}\\]", "", text).split()
        bursts = [" ".join(words[i : i + 5]) for i in range(0, len(words), 5)]
        span = max(length - PAD, 0.5) / max(len(bursts), 1)
        for i, burst in enumerate(bursts):
            a, b = _stamp(start + i * span), _stamp(start + (i + 1) * span)
            out.append(f"Dialogue: 0,{a},{b},Default,,0,0,0,,{burst}")
        start += length
    return "\n".join(out) + "\n"


def _ffmpeg(args: list[str], cwd: Path) -> None:
    import imageio_ffmpeg

    try:
        done = subprocess.run(  # noqa: S603  (our own fixed argument list, run in the job's folder)
            [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *args],
            cwd=cwd,
            # not captured: with pipes to read, sleeping through the limit fails a render that worked
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=RENDER_TIMEOUT,
            creationflags=BELOW_NORMAL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise Failed("the render took too long") from None
    if done.returncode != 0:
        raise Failed("the render failed")


def render(folder: Path, lines: list[str], lengths: list[float]) -> Path:
    """Turn the scenes, voice.wav and the captions into video.mp4 (1080x1920, H.264 and AAC). A scene is a
    moving clip (scene0.mp4, from comfy.py) or else a still picture (scene0.img), which is slowly zoomed."""
    (folder / "captions.ass").write_text(captions(lines, lengths), "utf-8")
    listing, start = [], 0
    for i, length in enumerate(lengths):
        frames = max(int(length * FPS), 1)
        centre = "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        zoom = f"zoompan=z='min(1+0.0006*on,1.12)':{centre}:d=1:s={WIDTH}x{HEIGHT}:fps={FPS}"
        source = ("-loop", "1", "-framerate", str(FPS), "-i", f"scene{i}.img")
        # a JPEG uses the full brightness range, and a video does not
        look = (
            "scale=1296:2304:force_original_aspect_ratio=increase:out_range=tv,format=yuv420p,"
            f"crop=1296:2304,{zoom},format=yuv420p"
        )
        if (folder / f"scene{i}.mp4").exists():
            source = ("-i", f"scene{i}.mp4")
            # 16 frames are two seconds: forward, then back. That 4 s cycle is smoothed from 8 to 30 a second
            # once (plus 4 frames of the next, for the smoothing to look ahead at), then its 120 frames repeat
            look = (
                "split[a][b];[b]reverse[r];[a][r]concat,loop=loop=1:size=32,trim=end_frame=36,setpts=N/(8*TB),"
                f"minterpolate=fps={FPS}:mi_mode=mci,"
                f"trim=end_frame={4 * FPS},loop=loop=-1:size={4 * FPS},setpts=N/({FPS}*TB),"
                f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={WIDTH}:{HEIGHT},setsar=1,format=yuv420p"
            )
        # captions are burned in here, at the scene's place in the whole video, so the picture is encoded once
        look += f",setpts=PTS+{start}/({FPS}*TB),subtitles=captions.ass,setpts=PTS-STARTPTS"
        # the video is copied below, not encoded again, so every scene must carry the same colour tags
        look += ",setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
        _ffmpeg(
            [
                *source,
                *("-an", "-vf", look),
                *("-frames:v", str(frames), "-c:v", "libx264", "-preset", "veryfast", "-crf", "23"),
                f"clip{i}.mp4",
            ],
            folder,
        )
        listing.append(f"file 'clip{i}.mp4'")
        start += frames
    (folder / "clips.txt").write_text("\n".join(listing) + "\n", "utf-8")
    _ffmpeg(
        [
            *("-f", "concat", "-safe", "0", "-i", "clips.txt", "-i", "voice.wav"),
            *("-map", "0:v", "-map", "1:a", "-c:v", "copy"),
            # not -shortest: on a busy laptop it sometimes drops the last frame
            *("-c:a", "aac", "-b:a", "128k", "-t", f"{start / FPS:.3f}", "-movflags", "+faststart"),
            "video.part.mp4",
        ],
        folder,
    )
    (folder / "video.part.mp4").replace(folder / "video.mp4")
    return folder / "video.mp4"
