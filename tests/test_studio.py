"""The studio: the brief, the checks that throw a bad script away, the picture answers, the voice-file hash
check and the captions. Every request goes to a fake transport; the one real ffmpeg run is skipped when the
video extra is not installed."""

import base64
import hashlib
import json
import subprocess
import sys
import time
import wave

import httpx
import pytest

from ahmad.core import studio

BRIEF = """# Laree
## URL
https://laree.example
## What it is
A web app that keeps plans in one calm place.
## Allowed claims
- keeps all your plans in one place
- free to start
## Never say
- guaranteed
- best in the world
## Angles
- why plans never stick
- a calm morning
## Style
soft watercolour
"""
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 2000


def good(**over):
    data = {
        "title": "Plans that stick",
        "description": "A calmer way to plan.",
        "scenes": [
            {"narration": "Tired of plans that never stick?", "picture": "a messy desk in soft light"},
            {"narration": "Laree keeps all your plans in one place.", "picture": "a tidy notebook"},
            {"narration": "It is free to start, so try it today.", "picture": "a sunrise over a desk"},
        ],
    }
    data.update(over)
    return json.dumps(data)


@pytest.fixture
def brief():
    return studio.parse_brief(BRIEF)


def test_the_brief_is_read_and_an_incomplete_one_is_not(brief):
    assert brief.name == "Laree" and brief.url == "https://laree.example"
    assert brief.allowed == ("keeps all your plans in one place", "free to start")
    assert brief.never == ("guaranteed", "best in the world") and len(brief.angles) == 2
    assert brief.style == "soft watercolour"
    assert studio.parse_brief("") is None
    assert studio.parse_brief(BRIEF).never == ("guaranteed", "best in the world")
    assert (
        studio.parse_brief(BRIEF.replace("- guaranteed\n", "-   \n- guaranteed\n")).never[0] == "guaranteed"
    )
    assert studio.parse_brief(BRIEF.replace("A web app", "REPLACE: a web app")) is None  # unfilled template
    assert studio.parse_brief(BRIEF.replace("## Allowed claims", "## Other")) is None
    assert studio.parse_brief(BRIEF.replace("https://laree.example", "laree.example")) is None


def test_a_good_script_passes(brief):
    script = studio.check_script(f"Here you go:\n```json\n{good()}\n```", brief, "why plans never stick")
    assert script.title == "Plans that stick" and len(script.scenes) == 3
    assert "https://laree.example" in studio.description(
        script, brief
    ) and "Made with AI" in studio.description(script, brief)


@pytest.mark.parametrize(
    "raw",
    [
        "not json at all",
        good(scenes=good() and json.loads(good())["scenes"][:2]),  # too few scenes
        good(title="The best in the world planner"),  # a forbidden phrase
        good(description="Guaranteed to work."),  # a forbidden phrase, in a different part
        good(title="Plan 10x faster"),  # a number the brief does not hold
        good(description="Visit https://evil.example now"),  # an address
        good(title="Use **Laree** today"),  # markdown
        good(scenes=[{"narration": "x" * 300, "picture": "a desk"}] * 3),  # too long a scene
    ],
)
def test_a_script_that_breaks_the_brief_is_thrown_away(brief, raw):
    with pytest.raises(studio.Failed):
        studio.check_script(raw, brief, "why plans never stick")


async def test_a_bad_script_is_asked_for_again_then_given_up(settings, brief):
    replies = iter(["nonsense", good()])

    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": next(replies)}}]})

    script = await studio.write_script(
        settings, brief, "a calm morning", transport=httpx.MockTransport(handler)
    )
    assert script.title == "Plans that stick"
    never = httpx.MockTransport(
        lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "no"}}]})
    )
    with pytest.raises(studio.Failed):
        await studio.write_script(settings, brief, "a calm morning", transport=never)


def test_a_picture_is_found_in_each_known_answer_shape_and_nothing_else():
    b64 = base64.b64encode(PNG).decode()
    assert studio._image_in({"image": b64}) == PNG
    assert studio._image_in({"artifacts": [{"base64": f"data:image/png;base64,{b64}"}]}) == PNG
    assert studio._image_in({"data": [{"b64_json": b64}]}) == PNG
    assert studio._image_in({"image": base64.b64encode(b"not a picture" * 200).decode()}) is None
    assert studio._image_in({"image": "!!!"}) is None and studio._image_in("text") is None


@pytest.mark.parametrize(("reason", "found"), [("CONTENT_FILTERED", None), ("ERROR", None), ("SUCCESS", PNG)])
def test_a_refused_picture_is_not_taken_for_a_picture(reason, found):
    art = {"base64": base64.b64encode(PNG).decode(), "finishReason": reason}
    assert studio._image_in({"artifacts": [art]}) == found


async def test_the_other_image_model_is_tried_when_the_first_is_refused(settings):
    seen = []
    b64 = base64.b64encode(PNG).decode()

    def handler(request):
        seen.append(request.url.path)
        assert not {"seed", "mode"} & set(json.loads(request.content))  # refused since December 2026
        if "flux.2" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, json={"image": b64})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await studio.picture(settings, client, "a desk", "") == PNG
    assert [p.rsplit("/", 1)[-1] for p in seen] == ["flux.2-klein-4b", "flux-3-image-klein"]
    assert "nvapi-SECRET" not in " ".join(seen)


async def test_a_busy_image_service_fails_with_a_fixed_reason(settings):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(429))) as client:
        with pytest.raises(studio.Failed, match="busy"):
            await studio.picture(settings, client, "a desk", "")


async def test_a_stop_between_two_pictures_asks_for_no_more(settings, brief, tmp_path, monkeypatch):
    async def picture(*a):
        return b"a picture"

    monkeypatch.setattr(studio, "picture", picture)
    script, said = studio.Script("Title", "About", (("One.", "a desk"),) * 3), iter([False, True])
    with pytest.raises(studio.Failed, match="stopped"):
        await studio.draw(settings, script, brief, tmp_path, stop=lambda: next(said))
    assert [p.name for p in tmp_path.glob("scene*")] == ["scene0.img"]


def test_voice_files_are_copied_only_when_their_hash_matches(tmp_path, monkeypatch):
    source, target = tmp_path / "src", tmp_path / "dst"
    source.mkdir()
    for name in studio.MODEL_FILES:
        (source / name).write_bytes(name.encode())
    with pytest.raises(studio.Failed):  # the files are there, but they are not the pinned ones
        studio.ensure_models(source, target)
    monkeypatch.setattr(studio, "MODEL_FILES", {n: studio._sha(source / n) for n in studio.MODEL_FILES})
    assert studio.ensure_models(source, target) == target
    (source / "voices-v1.0.bin").write_bytes(b"swapped afterwards")
    assert studio.ensure_models(source, target) == target  # core keeps loading its own copy
    (target / "voices-v1.0.bin").write_bytes(b"tampered")
    with pytest.raises(studio.Failed):  # a changed copy is replaced only from a source that matches
        studio.ensure_models(source, target)


def own_files(folder, **contents):
    """Write some files and return the table of their hashes, as callmodels holds one for the speech files."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in contents.items():
        (folder / name).write_bytes(data)
    return {name: studio._sha(folder / name) for name in contents}


def test_ensure_models_takes_its_own_table_of_files(tmp_path):
    source, target = tmp_path / "src", tmp_path / "nested" / "dst"
    files = own_files(source, **{"model.bin": b"weights", "config.json": b"{}"})
    assert studio.ensure_models(source, target, files) == target
    assert sorted(p.name for p in target.iterdir()) == ["config.json", "model.bin"]  # exactly those, no .part
    assert (target / "model.bin").read_bytes() == b"weights"
    # the voice files are not asked for when another table is given, and nothing is copied twice
    (source / "model.bin").write_bytes(b"swapped afterwards")
    assert studio.ensure_models(source, target, files) == target
    assert (target / "model.bin").read_bytes() == b"weights"


def test_ensure_models_with_its_own_table_refuses_a_wrong_hash_and_leaves_no_file(tmp_path):
    source, target = tmp_path / "src", tmp_path / "dst"
    files = own_files(source, **{"a.bin": b"one", "b.bin": b"two"})
    (source / "b.bin").write_bytes(b"not the pinned file")
    with pytest.raises(studio.Failed):
        studio.ensure_models(source, target, files)
    assert [p.name for p in target.iterdir()] == [
        "a.bin"
    ]  # the good one was copied; the bad one left nothing
    with pytest.raises(studio.Failed):
        studio.ensure_models(tmp_path / "missing", tmp_path / "other", files)  # nothing to copy from
    (target / "a.bin").write_bytes(b"tampered")
    (source / "b.bin").write_bytes(b"two")
    assert (
        studio.ensure_models(source, target, files) == target
    )  # a changed copy is replaced from a good source
    assert (target / "a.bin").read_bytes() == b"one"


def test_ensure_models_without_a_table_still_uses_the_current_voice_files(tmp_path, monkeypatch):
    source, target = tmp_path / "src", tmp_path / "dst"
    files = own_files(source, **{"only.bin": b"x"})
    monkeypatch.setattr(
        studio, "MODEL_FILES", files
    )  # looked up when called, not when the function was defined
    assert studio.ensure_models(source, target) == target and (target / "only.bin").read_bytes() == b"x"


def test_captions_cover_the_whole_narration_in_bursts_and_carry_no_markup():
    text = studio.captions(["One two three four five six seven {x}", "Eight nine."], [4.0, 2.5])
    dialogue = [line for line in text.splitlines() if line.startswith("Dialogue")]
    assert len(dialogue) == 3 and dialogue[0].endswith("One two three four five")
    assert "{" not in "".join(dialogue) and "0:00:04.00" in dialogue[2]


def test_a_real_render_makes_a_vertical_video_with_sound(tmp_path):
    ffmpeg = pytest.importorskip("imageio_ffmpeg").get_ffmpeg_exe()
    for i in range(2):
        subprocess.run(  # noqa: S603
            [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x3355aa:s=752x1392"]
            + ["-frames:v", "1", "-f", "image2", "-c:v", "png", str(tmp_path / f"scene{i}.img")],
            check=True,
        )
    with wave.open(str(tmp_path / "voice.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * 24000 * 2)
    video = studio.render(tmp_path, ["Hello there friend.", "Try it today."], [1.0, 1.0])
    info = subprocess.run([ffmpeg, "-hide_banner", "-i", str(video)], capture_output=True, text=True).stderr  # noqa: S603
    assert (
        "1080x1920" in info
        and "h264" in info
        and "aac" in info
        and not (tmp_path / "video.part.mp4").exists()
    )


def test_a_real_render_of_a_moving_clip_lasts_as_long_as_the_narration(tmp_path):
    ffmpeg = pytest.importorskip("imageio_ffmpeg").get_ffmpeg_exe()
    subprocess.run(  # noqa: S603
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=96x168:r=8"]
        + ["-frames:v", "16", "-pix_fmt", "yuv420p", str(tmp_path / "scene0.mp4")],
        check=True,
    )
    with wave.open(str(tmp_path / "voice.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * 24000 * 5)
    # 5 s is longer than one forward-and-back pass (4 s), so the clip has to loop
    video = studio.render(tmp_path, ["Hello there friend."], [5.0])
    info = subprocess.run(  # noqa: S603
        [ffmpeg, "-hide_banner", "-i", str(video), "-map", "0:v", "-f", "null", "-"],
        capture_output=True,
        text=True,
    ).stderr
    assert "1080x1920" in info and "h264" in info and "aac" in info and "Duration: 00:00:05.0" in info
    assert "frame=  150" in info  # the picture stream itself is that long, not only the sound


def test_a_number_must_be_a_whole_number_the_brief_holds():
    brief = studio.parse_brief(BRIEF.replace("free to start", "ready in 10 minutes"))
    studio.check_script(good(title="Ready in 10 minutes"), brief, "a calm morning")
    with pytest.raises(studio.Failed):  # "1" is inside "10" but is not the number the brief holds
        studio.check_script(good(title="Ready in 1 minute"), brief, "a calm morning")


def test_a_render_past_two_cycles_with_a_still_scene_keeps_every_frame(tmp_path, monkeypatch):
    ffmpeg = pytest.importorskip("imageio_ffmpeg").get_ffmpeg_exe()
    subprocess.run(  # noqa: S603
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=96x168:r=8"]
        + ["-frames:v", "16", "-pix_fmt", "yuv420p", str(tmp_path / "scene0.mp4")],
        check=True,
    )
    subprocess.run(  # noqa: S603
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x3355aa:s=752x1392"]
        + ["-frames:v", "1", "-f", "image2", "-c:v", "png", str(tmp_path / "scene1.img")],
        check=True,
    )
    with wave.open(str(tmp_path / "voice.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * 24000 * 11)
    runs, real = [], studio._ffmpeg
    monkeypatch.setattr(studio, "_ffmpeg", lambda args, cwd: (runs.append(args), real(args, cwd)))
    video = studio.render(tmp_path, ["Hello there friend.", "Try it today."], [9.37, 1.01])
    second = next(a for a in runs if a[-1] == "clip1.mp4")
    assert "setpts=PTS+281/(30*TB),subtitles=" in second[second.index("-vf") + 1]  # its own captions
    info = subprocess.run(  # noqa: S603
        [ffmpeg, "-hide_banner", "-i", str(video), "-map", "0:v", "-f", "null", "-"],
        capture_output=True,
        text=True,
    ).stderr
    assert "frame=  311" in info  # 281 + 30


def test_a_jpeg_scene_keeps_its_brightness(tmp_path):
    ffmpeg = pytest.importorskip("imageio_ffmpeg").get_ffmpeg_exe()
    subprocess.run(  # noqa: S603
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=white:s=752x1392"]
        + [
            "-frames:v",
            "1",
            "-pix_fmt",
            "yuvj420p",
            "-f",
            "image2",
            "-c:v",
            "mjpeg",
            str(tmp_path / "scene0.img"),
        ],
        check=True,
    )
    with wave.open(str(tmp_path / "voice.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * 12000)
    video = studio.render(tmp_path, ["Hello."], [0.2])
    look = "crop=100:100:0:0,signalstats,metadata=print"
    out = subprocess.run(  # noqa: S603
        [ffmpeg, "-hide_banner", "-i", str(video), "-vf", look, "-frames:v", "1", "-f", "null", "-"],
        capture_output=True,
        text=True,
    ).stderr
    white = float(out.split("signalstats.YAVG=")[1].split()[0])
    assert 233 <= white <= 237  # white in a video is 235, not 255


def test_a_copy_that_fails_leaves_no_half_file(tmp_path, monkeypatch):
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    (source / "a.bin").write_bytes(b"model")

    def full(_src, dst):
        dst.write_bytes(b"mo")
        raise OSError("no space left")

    monkeypatch.setattr(studio.shutil, "copyfile", full)
    with pytest.raises(OSError):
        studio.ensure_models(source, target, {"a.bin": hashlib.sha256(b"model").hexdigest()})
    assert list(target.iterdir()) == []


def test_a_laptop_that_slept_during_a_render_does_not_fail_it(tmp_path, monkeypatch):
    ffmpeg = pytest.importorskip("imageio_ffmpeg")
    monkeypatch.setattr(ffmpeg, "get_ffmpeg_exe", lambda: sys.executable)
    real, start, run = time.monotonic, time.monotonic(), subprocess.run
    # python instead of ffmpeg, with a clock that jumps eight hours while it works
    monkeypatch.setattr(subprocess, "_time", lambda: real() + (8 * 3600 if real() - start > 0.3 else 0))
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **k: run([argv[0], "-c", "import time; time.sleep(1)"], **k)
    )
    studio._ffmpeg([], tmp_path)
