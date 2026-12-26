"""Moving clips from ComfyUI. Every request goes to a fake transport: a real ComfyUI may be running on this
laptop and these tests must never reach it."""

import asyncio
import json
import time

import httpx
import pytest

from ahmad.core import comfy, studio
from ahmad.core.config import Settings

SCRIPT = studio.Script("Title", "About", (("One.", "a desk"), ("Two.", "a notebook")))
BRIEF = studio.Brief("Laree", "https://laree.example", "A planner.", ("plans",), (), ("one",), "watercolour")


def mp4(n: int) -> bytes:
    return b"\0\0\0\x18ftypisom" + b"clip %d" % n


class Comfy:
    """A fake ComfyUI. `mode[n]` says what job n (from 0) does: "ok", "error", "html" or "wait"."""

    def __init__(self, folder, *mode):
        self.folder, self.mode = folder, mode
        self.requests: list[tuple[str, str, object]] = []
        self.jobs = 0
        self.polled = False
        self.had_first_clip = None

    def __call__(self, request):
        path = request.url.path
        body = json.loads(request.content) if request.content else dict(request.url.params)
        self.requests.append((request.method, path, body))
        if path == "/prompt":
            if self.jobs == 1:
                self.had_first_clip = (self.folder / "scene0.mp4").exists()
            self.jobs += 1
            return httpx.Response(200, json={"prompt_id": f"job{self.jobs - 1}"})
        if path.startswith("/history/"):
            self.polled = True
            job = path.rsplit("/", 1)[-1]
            kind = self.mode[int(job[3:])] if self.mode else "ok"
            if kind == "wait":
                return httpx.Response(200, json={})
            made = {"filename": f"{job}.mp4", "subfolder": "", "type": "temp"}
            outputs = {} if kind == "error" else {"8": {"gifs": [made]}}
            return httpx.Response(200, json={job: {"outputs": outputs}})
        if path == "/view":
            n = int(body["filename"][3:-4])
            html = self.mode and self.mode[n] == "html"
            return httpx.Response(200, content=b"<html>nope</html>" if html else mp4(n))
        return httpx.Response(200, json={})

    def sent(self, path):
        return [body for _, p, body in self.requests if p == path]


async def run(settings, tmp_path, handler, **kw):
    return await comfy.clips(settings, SCRIPT, BRIEF, tmp_path, transport=httpx.MockTransport(handler), **kw)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(comfy, "POLL_SECONDS", 0)


async def test_every_scene_gets_its_clip_and_the_memory_is_freed(settings, tmp_path):
    fake = Comfy(tmp_path)
    assert await run(settings, tmp_path, fake) is True
    assert [(tmp_path / f"scene{i}.mp4").read_bytes() for i in range(2)] == [mp4(0), mp4(1)]
    prompts = [b["prompt"]["3"]["inputs"]["text"] for b in fake.sent("/prompt")]
    assert prompts == [f"{x}. watercolour. scenery, no humans" for x in ("a desk", "a notebook")]
    assert fake.sent("/view")[0] == {"filename": "job0.mp4", "subfolder": "", "type": "temp"}
    assert fake.sent("/free") == [{"unload_models": True, "free_memory": True}]
    assert not fake.sent("/interrupt")


async def test_a_comfy_that_is_not_running_means_still_pictures(settings, tmp_path):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    assert await run(settings, tmp_path, refuse) is False and not list(tmp_path.glob("scene*"))


async def test_a_failed_clip_is_replaced_when_half_of_them_are_made(settings, tmp_path):
    fake = Comfy(tmp_path, "ok", "error")
    assert await run(settings, tmp_path, fake) is True
    assert [(tmp_path / f"scene{i}.mp4").read_bytes() for i in range(2)] == [mp4(0), mp4(0)]


async def test_with_less_than_half_made_still_pictures_are_drawn(settings, tmp_path):
    fake = Comfy(tmp_path, "ok", "error")
    script = studio.Script("Title", "About", (("One.", "a desk"),) * 3)
    done = await comfy.clips(settings, script, BRIEF, tmp_path, transport=httpx.MockTransport(fake))
    assert done is False and fake.had_first_clip and not list(tmp_path.glob("scene*"))


async def test_a_clip_already_made_is_not_made_again(settings, tmp_path):
    (tmp_path / "scene0.mp4").write_bytes(mp4(7))
    fake = Comfy(tmp_path)
    assert await run(settings, tmp_path, fake) is True
    assert fake.jobs == 1 and (tmp_path / "scene0.mp4").read_bytes() == mp4(7)


@pytest.mark.parametrize("cut", ["download", "copy"])
async def test_a_clip_cut_off_while_it_is_saved_does_not_count_as_made(settings, tmp_path, monkeypatch, cut):
    def half(*to):
        with open(to[-1], "wb") as f:
            f.write(b"abc")
        raise OSError("the disk is full")

    if cut == "download":
        monkeypatch.setattr(comfy.Path, "write_bytes", lambda path, data: half(path))
    else:
        monkeypatch.setattr(comfy.shutil, "copyfile", half)
    with pytest.raises(OSError):
        await run(settings, tmp_path, Comfy(tmp_path, "ok", "error"))
    assert all(p.stat().st_size > 3 for p in tmp_path.glob("scene*.mp4"))


async def test_switching_comfyui_off_leaves_no_old_clip_for_the_renderer(settings, tmp_path):
    (tmp_path / "scene0.mp4").write_bytes(mp4(7))
    off = settings.model_copy(update={"ahmad_comfy_url": ""})
    assert await run(off, tmp_path, Comfy(tmp_path)) is False and not list(tmp_path.glob("scene*"))


@pytest.mark.parametrize(("status", "up"), [(200, True), (500, False)])
async def test_awake_says_whether_comfyui_answers(settings, status, up):
    web = httpx.MockTransport(lambda request: httpx.Response(status))
    assert await comfy.awake(settings, web) is up


async def test_an_answer_that_is_not_a_video_is_refused(settings, tmp_path):
    assert await run(settings, tmp_path, Comfy(tmp_path, "html")) is False
    assert not list(tmp_path.glob("scene*"))


async def test_a_stop_mid_clip_cancels_the_job_and_raises(settings, tmp_path):
    fake = Comfy(tmp_path, "wait")
    once = iter([True])  # said, then taken back at once: still a stop, not a clip that failed
    with pytest.raises(comfy.Paused):
        await run(settings, tmp_path, fake, stop=lambda: next(once, False))
    assert fake.sent("/queue") == [{"delete": ["job0"]}]
    assert fake.sent("/interrupt") == [{"prompt_id": "job0"}]


async def test_a_stop_during_the_last_download_raises_and_keeps_the_clips(settings, tmp_path):
    fake = Comfy(tmp_path)
    with pytest.raises(studio.Failed, match="stopped"):
        await run(settings, tmp_path, fake, stop=lambda: len(fake.sent("/view")) == 2)
    assert len(list(tmp_path.glob("scene*.mp4"))) == 2


async def test_a_clip_that_takes_too_long_is_cancelled(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(comfy, "CLIP_SECONDS", -1)
    fake = Comfy(tmp_path, "wait")
    assert await run(settings, tmp_path, fake) is False
    assert fake.sent("/queue") == [{"delete": ["job0"]}]
    assert fake.sent("/interrupt") == [{"prompt_id": "job0"}]


async def test_a_blank_address_sends_nothing(settings, tmp_path):
    fake = Comfy(tmp_path)
    off = settings.model_copy(update={"ahmad_comfy_url": ""})
    assert await run(off, tmp_path, fake) is False and not fake.requests


def configured(url: str) -> str:
    return Settings(_env_file=None, ahmad_comfy_url=url).ahmad_comfy_url


def test_an_address_on_this_laptop_is_accepted():
    assert configured("http://127.0.0.1:8188") == "http://127.0.0.1:8188"
    assert configured(" http://127.0.0.1:9000/ ") == "http://127.0.0.1:9000"


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.5:8188",
        "http://localhost:8188",
        "https://127.0.0.1:8188",
        "http://127.0.0.1.evil.com:8188",
        "http://127.0.0.1:8188.evil.com",
        "http://127.0.0.1:8188/x",
        "http://user@127.0.0.1:8188",
        "http://127.0.0.1:8188@evil.com",
        "http://127.0.0.1",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:0",
    ],
)
def test_any_other_address_counts_as_blank(url):
    assert configured(url) == ""


async def test_a_failed_clean_up_keeps_the_finished_clips(settings, tmp_path):
    def handler(request):
        path = request.url.path
        if path == "/free":
            raise httpx.ReadTimeout("slow")
        if path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "j"})
        if path.startswith("/history/"):
            made = {"filename": "a.mp4", "subfolder": "", "type": "temp"}
            return httpx.Response(200, json={"j": {"outputs": {"8": {"gifs": [made]}}}})
        return httpx.Response(200, content=b"\0\0\0\x18ftypisom" + b"\0" * 50)

    script = studio.Script("Title", "About", (("Say one thing.", "a desk"),))
    brief = studio.Brief("L", "https://l.example", "A planner.", ("plans",), (), ("one",), "")
    done = await comfy.clips(settings, script, brief, tmp_path, transport=httpx.MockTransport(handler))
    assert done and (tmp_path / "scene0.mp4").exists()


async def test_a_cancel_stays_a_cancel_and_still_stops_the_clip(settings, tmp_path, monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/queue":
            raise httpx.ConnectError("gone")
        if request.url.path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "j"})
        return httpx.Response(200, json={})

    async def cancelled(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(comfy.asyncio, "sleep", cancelled)
    script = studio.Script("Title", "About", (("Say one thing.", "a desk"),))
    brief = studio.Brief("L", "https://l.example", "A planner.", ("plans",), (), ("one",), "")
    with pytest.raises(asyncio.CancelledError):
        await comfy.clips(settings, script, brief, tmp_path, transport=httpx.MockTransport(handler))
    assert "/interrupt" in seen


async def test_one_late_answer_does_not_throw_the_clips_away(settings, tmp_path):
    fake, late = Comfy(tmp_path), []

    def handler(request):
        if request.url.path == "/history/job1" and not late:
            late.append(1)
            raise httpx.ReadTimeout("busy")
        return fake(request)

    assert await run(settings, tmp_path, handler) is True and late


async def test_a_laptop_that_slept_during_a_clip_keeps_waiting_for_it(settings, tmp_path, monkeypatch):
    asleep, looks = [0.0], []

    class Slow(Comfy):
        def __call__(self, request):
            if request.url.path == "/history/job1" and len(looks) < 3:
                looks.append(1)
                asleep[0] = 8 * 3600.0  # the lid was closed after the first look
                return httpx.Response(200, json={})
            return super().__call__(request)

    real = time.monotonic
    monkeypatch.setattr(comfy.time, "monotonic", lambda: real() + asleep[0])
    monkeypatch.setattr(comfy, "POLL_SECONDS", 0)
    fake = Slow(tmp_path)
    assert await run(settings, tmp_path, fake) is True
    assert len(looks) == 3 and not fake.sent("/interrupt")
    assert (tmp_path / "scene1.mp4").read_bytes() == mp4(1)
