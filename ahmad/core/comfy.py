"""Moving pictures for the video factory, made on this laptop by the owner's own ComfyUI
(spec/SPEC-uploads.md, section 7). ComfyUI runs on the owner's account and only while they have it open; core
talks to it over 127.0.0.1 and needs no key. Nothing leaves the laptop. When it is not running, or a clip
fails, the factory draws still pictures instead. No prompt and no server text is ever put in an error or a
log."""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from ahmad.core.config import Settings
from ahmad.core.studio import NEGATIVE, Brief, Failed, Script, seed_of

CLIP_SECONDS = 45 * 60  # the most one clip may take: about 20 minutes on the owner's laptop, which has no GPU
POLL_SECONDS = 5
MAX_CLIP_BYTES = 200_000_000


def graph(prompt: str, seed: int) -> dict:
    """The workflow: SD 1.5 (DreamShaper 8) with AnimateDiff and the LCM LoRA, 16 frames at 8 a second. The
    model names are the files in the owner's ComfyUI; the clip goes to its temp folder, which it empties."""

    def node(kind: str, **inputs) -> dict:
        return {"class_type": kind, "inputs": inputs}

    return {
        "1": node("CheckpointLoaderSimple", ckpt_name="DreamShaper8_pruned.safetensors"),
        "2": node(
            "LoraLoader",
            model=["1", 0],
            clip=["1", 1],
            lora_name="lcm-lora-sdv1-5.safetensors",
            strength_model=1,
            strength_clip=1,
        ),
        "3": node("CLIPTextEncode", clip=["2", 1], text=prompt),
        "4": node("CLIPTextEncode", clip=["2", 1], text=NEGATIVE),
        "5": node("EmptyLatentImage", width=384, height=672, batch_size=16),
        "6": node(
            "KSampler",
            model=["9", 0],
            positive=["3", 0],
            negative=["4", 0],
            latent_image=["5", 0],
            seed=seed,
            steps=4,  # as sharp and steady as 6 in two scenes compared on 2026-12-24, in 60% of the time
            cfg=1.0,
            sampler_name="lcm",
            scheduler="sgm_uniform",
            denoise=1,
        ),
        "7": node("VAEDecode", samples=["6", 0], vae=["10", 0]),
        "8": node(
            "VHS_VideoCombine",
            images=["7", 0],
            frame_rate=8,
            loop_count=0,
            filename_prefix="ahmad",
            format="video/h264-mp4",
            pix_fmt="yuv420p",
            crf=17,
            pingpong=False,
            save_output=False,
        ),
        "9": node(
            "ADE_AnimateDiffLoaderGen1",
            model=["2", 0],
            model_name="mm_sd_v15_v2.ckpt",
            beta_schedule="lcm >> sqrt_linear",
        ),
        "10": node("VAELoader", vae_name="taesd"),
    }


class Paused(Failed):
    """The work is put down, not failed: its script and finished clips stay for the next try."""


async def awake(s: Settings, transport: httpx.AsyncBaseTransport | None = None) -> bool:
    try:
        async with httpx.AsyncClient(timeout=5, transport=transport, trust_env=False) as client:
            return (await client.get(f"{s.ahmad_comfy_url.rstrip('/')}/system_stats")).is_success
    except httpx.HTTPError:
        return False


async def _tidy(client: httpx.AsyncClient, path: str, body: dict) -> None:
    """A clean-up request. Its failure must not lose finished clips or hide why the work stopped."""
    try:
        await client.post(path, json=body)
    except httpx.HTTPError:
        pass


async def _clip(client: httpx.AsyncClient, prompt: str, seed: int, stop: Callable[[], bool]) -> bytes:
    r = await client.post("/prompt", json={"prompt": graph(prompt, seed)})
    r.raise_for_status()
    job = r.json()["prompt_id"]
    spent, last = 0.0, time.monotonic()
    try:
        while True:
            # a laptop busy with the clip may answer late: that costs one look, not every clip made so far
            with contextlib.suppress(httpx.TimeoutException):
                if done := (await client.get(f"/history/{job}")).json().get(job):
                    break
            if stop():
                raise Paused("I was stopped")
            spent, last = spent + min(time.monotonic() - last, 120), time.monotonic()  # asleep hardly counts
            if spent > CLIP_SECONDS:
                raise Failed("a clip took too long")
            await asyncio.sleep(POLL_SECONDS)
    except BaseException:  # give the laptop back: take the clip out of the queue, or stop it if it is running
        await _tidy(client, "/queue", {"delete": [job]})
        await _tidy(client, "/interrupt", {"prompt_id": job})
        raise
    made = done["outputs"]["8"]["gifs"][0]  # the node lists its videos under "gifs"
    where = {k: made[k] for k in ("filename", "subfolder", "type")}
    r = await client.get("/view", params=where)
    r.raise_for_status()
    if r.content[4:8] != b"ftyp" or len(r.content) > MAX_CLIP_BYTES:
        raise Failed("a clip was not a video")
    return r.content


async def clips(
    s: Settings,
    script: Script,
    brief: Brief,
    folder: Path,
    *,
    stop: Callable[[], bool] = lambda: False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Save one moving clip per scene in `folder` as scene<i>.mp4; one already there is kept. When ComfyUI
    fails with at least half of them made, those are used again for the rest. False, with no clip left behind,
    when it is switched off, not running or failed before that. Raises Paused when `stop()` says so, and the
    finished clips stay for the next try."""
    if not s.ahmad_comfy_url:
        for path in folder.glob("scene*.mp4"):  # the renderer would take these before the new pictures
            path.unlink()
        return False
    # trust_env=False: a proxy setting must never carry this off the laptop
    async with httpx.AsyncClient(
        base_url=s.ahmad_comfy_url, timeout=60, transport=transport, trust_env=False
    ) as client:
        try:
            (await client.get("/system_stats", timeout=5)).raise_for_status()
            for i, (_, shows) in enumerate(script.scenes):
                if (folder / f"scene{i}.mp4").exists():
                    continue
                # cfg 1.0 (LCM) ignores the negative prompt, so "no people" has to be said here
                look = brief.style or "detailed digital painting, soft light, calm colours"
                prompt = f"{shows}. {look}. scenery, no humans"
                part = folder / "scene.part"  # a clip cut off while it is written must not count as made
                part.write_bytes(await _clip(client, prompt, seed_of(script) + i, stop))
                part.replace(folder / f"scene{i}.mp4")
                if stop():  # said while the last answer or the download was on its way
                    raise Paused("I was stopped")
            await _tidy(client, "/free", {"unload_models": True, "free_memory": True})
            return True
        except Paused:
            raise
        except (Failed, httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            if stop():
                raise Paused("I was stopped") from None
            made = sorted(folder.glob("scene*.mp4"))
            if 2 * len(made) < len(script.scenes):
                for path in made:
                    path.unlink()
                return False
            for i in range(len(made), len(script.scenes)):  # they are made in order, so the last ones miss
                shutil.copyfile(made[i - len(made)], folder / "scene.part")
                (folder / "scene.part").replace(folder / f"scene{i}.mp4")
            await _tidy(client, "/free", {"unload_models": True, "free_memory": True})
            return True
