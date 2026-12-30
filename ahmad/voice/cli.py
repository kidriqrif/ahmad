"""`ahmad-voice`: the owner's voice frontend for Ahmad. Speech models load lazily, so `send` starts fast and
works without the voice extra. `ahmad-voicew` is the same program without a console, for logon."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import typer

from ahmad.core.importenv import parse
from ahmad.core.logfile import log_to
from ahmad.voice.client import CoreClient
from ahmad.voice.hotkey import TALK_KEY

app = typer.Typer(add_completion=False, no_args_is_help=True)

APP_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Ahmad"
VOICE_DIR = APP_DIR / "voice"
SETTINGS = APP_DIR / "voice.env"  # AHMAD_VOICE, AHMAD_HOTKEY and the like
Stt = typer.Option("base.en", envvar="AHMAD_STT_MODEL", help="faster-whisper model")
Voice_ = typer.Option("am_michael", envvar="AHMAD_VOICE", help="Kokoro voice")
TtsModel = typer.Option("kokoro-v1.0.int8.onnx", envvar="AHMAD_TTS_MODEL", help="file in --voice-dir")
Speed = typer.Option(1.0, min=0.5, max=2.0, envvar="AHMAD_SPEED", help="speaking speed, 1 is normal")
VoiceDir = typer.Option(VOICE_DIR, envvar="AHMAD_VOICE_DIR")
EndSilence = typer.Option(
    0.8, min=0.3, max=3.0, envvar="AHMAD_END_SILENCE", help="seconds of quiet that end a turn"
)
Key = typer.Option(TALK_KEY, envvar="AHMAD_HOTKEY", help="the talk key")
Wake = typer.Option(
    True, "--wake/--no-wake", envvar="AHMAD_WAKE", help='listen for "hey Jarvis" once your voice is learnt'
)
Out = typer.Option(..., "-o", "--out", help="WAV file to write")


def load_settings(path: Path) -> None:
    """KEY=value lines from voice.env become environment variables; ones already set win."""
    if path.exists():
        for key, value in parse(path.read_bytes(), str(path)).items():
            os.environ.setdefault(key, value)


@app.callback()
def main() -> None:
    if sys.stderr is None:  # started by ahmad-voicew: there is no console to write to
        log_to(APP_DIR / "voice.log")
    load_settings(SETTINGS)  # before the command reads its options


def _online(v, log=lambda line: None) -> None:
    """Better hearing from Groq, if voice.env has a key. Only there: taking the line out turns it off."""
    from ahmad.voice.speech import Groq

    lines = parse(SETTINGS.read_bytes(), str(SETTINGS)) if SETTINGS.exists() else {}
    if key := lines.get("GROQ_API_KEY", "").strip():
        v.online = Groq(key, log=log)


def _models(stt: str, voice: str, tts_model: str, voice_dir: Path, speed: float = 1.0):
    from ahmad.voice.speech import Ears, Mouth

    return Ears(stt), Mouth(voice_dir, voice, tts_model, speed)


@app.command()
def run(
    stt: str = Stt,
    voice: str = Voice_,
    tts_model: str = TtsModel,
    voice_dir: Path = VoiceDir,
    end_silence: float = EndSilence,
    hotkey: str = Key,
    speed: float = Speed,
    wake: bool = Wake,
) -> None:
    """The daemon: hotkey, wake word, mic, speech to text, core, text to speech, speaker."""
    os.environ.setdefault("HF_HUB_OFFLINE", "1")  # models are fetched at install time, never at startup
    from ahmad.voice import wake as wakeword
    from ahmad.voice.audio import Speaker
    from ahmad.voice.daemon import Voice, log
    from ahmad.voice.dimmer import Dimmer
    from ahmad.voice.voiceprint import PRINT, Voiceprint

    t = time.monotonic()
    ears, mouth = _models(stt, voice, tts_model, voice_dir, speed)
    log(f"models loaded in {time.monotonic() - t:.1f}s (stt {stt}, voice {voice})")
    v = Voice(ears, mouth, Speaker(), CoreClient(), end_silence=end_silence, mine=Voiceprint(voice_dir, log))
    v.wake_ready = lambda: (voice_dir / PRINT).exists()  # no guest can start a turn before it knows you
    v.may_leave = v.mine.may_leave
    _online(v, log)
    log(f"hearing: the laptop{', then Groq' if v.online else ' alone'}")
    if wake and wakeword.ready(voice_dir):
        try:
            v.wake, v.wake_dir = wakeword.load(voice_dir), voice_dir
        except Exception as e:  # a broken wake model must never stop the hotkey working
            log(f"wake word: could not load ({e.__class__.__name__}); the key still works")
        else:
            log('wake word: "hey Jarvis" (once your voice is learnt)')
    elif wake:
        log("wake word: its files are missing; run ops\\install-voice.ps1 to fetch them")
    v.dimmer = Dimmer(APP_DIR / "brightness.json", v.may_dim, log)
    asyncio.run(v.serve(hotkey))


@app.command()
def fetch(stt: str = Stt) -> None:
    """Download the speech-to-text model now: the daemon never downloads at startup."""
    from faster_whisper import WhisperModel

    WhisperModel(stt, compute_type="int8")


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
    speed: float = Speed,
) -> None:
    """Text to speech into a WAV file (never the speaker)."""
    import numpy as np

    from ahmad.speakable import sentences
    from ahmad.voice.audio import write_wav
    from ahmad.voice.speech import Mouth

    mouth = Mouth(voice_dir, voice, tts_model, speed)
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


if __name__ == "__main__":
    app()
