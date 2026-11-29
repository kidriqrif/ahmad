"""`ahmad-voice`: the owner's voice frontend for Ahmad. Speech models load lazily, so `trigger` and
`send` start fast and work without the voice extra."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import typer

from ahmad.voice.client import CoreClient

app = typer.Typer(add_completion=False, no_args_is_help=True)

VOICE_DIR = Path.home() / ".local/share/ahmad/voice"
Stt = typer.Option("base.en", envvar="AHMAD_STT_MODEL", help="faster-whisper model")
Voice_ = typer.Option("am_michael", envvar="AHMAD_VOICE", help="Kokoro voice")
TtsModel = typer.Option("kokoro-v1.0.int8.onnx", envvar="AHMAD_TTS_MODEL", help="file in --voice-dir")
VoiceDir = typer.Option(VOICE_DIR, envvar="AHMAD_VOICE_DIR")
EndSilence = typer.Option(
    0.8, min=0.3, max=3.0, envvar="AHMAD_END_SILENCE", help="seconds of quiet that end a turn"
)
Out = typer.Option(..., "-o", "--out", help="WAV file to write")


def _models(stt: str, voice: str, tts_model: str, voice_dir: Path):
    from ahmad.voice.speech import Ears, Mouth

    return Ears(stt), Mouth(voice_dir, voice, tts_model)


@app.command()
def run(
    stt: str = Stt,
    voice: str = Voice_,
    tts_model: str = TtsModel,
    voice_dir: Path = VoiceDir,
    end_silence: float = EndSilence,
) -> None:
    """The daemon: hotkey, mic, speech to text, core, text to speech, speaker."""
    from ahmad.voice.audio import Speaker
    from ahmad.voice.daemon import Voice, log

    t = time.monotonic()
    ears, mouth = _models(stt, voice, tts_model, voice_dir)
    log(f"models loaded in {time.monotonic() - t:.1f}s (stt {stt}, voice {voice})")
    asyncio.run(Voice(ears, mouth, Speaker(), CoreClient(), end_silence=end_silence).serve())


@app.command()
def trigger() -> None:
    """Start a turn (what the hotkey runs). Barges in if Ahmad is talking."""
    from ahmad.voice.client import trigger as poke

    if not poke():
        typer.echo("ahmad-voice isn't running: systemctl --user start ahmad-voice", err=True)
        raise typer.Exit(1)


@app.command()
def file(
    audio_in: Path,
    out: Path = Out,
    stt: str = Stt,
    voice: str = Voice_,
    tts_model: str = TtsModel,
    voice_dir: Path = VoiceDir,
) -> None:
    """One whole turn with WAV files standing in for the mic and the speaker."""
    from ahmad.voice.audio import WavSink, wav_source
    from ahmad.voice.daemon import Voice

    ears, mouth = _models(stt, voice, tts_model, voice_dir)

    async def go() -> None:
        core = CoreClient()
        await core.connect()
        sink = WavSink()
        v = Voice(ears, mouth, sink, core, source=lambda: wav_source(audio_in))
        v.on_heard = lambda text: typer.echo(f"heard: {text}")
        v.on_said = lambda text: typer.echo(f"ahmad: {text}")
        answered = await v.turn()
        await core.close()
        sink.save(out)
        m = v.marks
        if answered:
            typer.echo(
                f"stt {m['transcribed'] - m['captured']:.2f}s, "
                f"first audio {m['first_audio'] - m['captured']:.2f}s after the endpoint fired"
            )
        else:
            typer.echo("heard nothing usable")

    asyncio.run(go())


@app.command()
def say(
    text: str,
    out: Path = Out,
    voice: str = Voice_,
    tts_model: str = TtsModel,
    voice_dir: Path = VoiceDir,
) -> None:
    """Text to speech into a WAV file (never the speaker)."""
    import numpy as np

    from ahmad.speakable import sentences
    from ahmad.voice.audio import write_wav
    from ahmad.voice.speech import Mouth

    mouth = Mouth(voice_dir, voice, tts_model)
    write_wav(out, np.concatenate([mouth.speak(s) for s in sentences(text)]))


@app.command()
def send(text: str) -> None:
    """Developer tool: send one transcript to the running core and print what Ahmad says."""

    async def go() -> None:
        c = CoreClient()
        await c.connect()
        async for line in c.ask(text):
            typer.echo(line)
        await c.close()

    asyncio.run(go())
