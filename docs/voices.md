# Ahmad's voice

The plan is a young Malay man's voice speaking plain English. **No free local TTS ships one.** Kokoro (used here)
and Piper have American, British and Indian-English male voices, and none sound Malay. Until a better option turns
up, pick the closest from the samples below.

## Listen and pick
Samples are on this laptop in `local\voice-samples\` in this folder (not in the repo). Every one says: "It's seven
thirty in the evening. It's twenty six degrees and drizzling in Singapore. Okay, I've stopped everything." They are
WAV files, so double-click to play them.

| Voice | Accent | Notes |
|---|---|---|
| `am_michael` | American | Current default (7.2 s for the test lines) |
| `am_adam`, `am_echo`, `am_eric`, `am_liam`, `am_onyx`, `am_puck`, `am_fenrir`, `am_santa` | American | `am_fenrir` is the quickest (5.8 s), `am_onyx` the slowest (8.4 s) |
| `bm_daniel`, `bm_fable`, `bm_george`, `bm_lewis` | British | |
| `hm_omega`, `hm_psi` | Indian English | Closest to a Southeast Asian accent, but not Malay |
| `hm_omega+am_michael` | blend, 50/50 | Softens the Indian accent |
| `hm_omega:0.6+am_onyx:0.4` | blend | Deeper. Sample file: `hm_omega06_plus_am_onyx04.wav` |
| `hm_psi+bm_george` | blend, 50/50 | |

Kokoro can blend any voices: `name:weight+name:weight` (equal weights if you leave them out). In the sample file
names, `+` is written `_plus_`.

## Switch
Changed on 2026-12-09: the owner wants a Jarvis-like voice, so Claude picked the calm British `bm_george`. The
earlier choice, from 2026-12-07, was `hm_omega+am_michael`. Samples of `bm_george`, `bm_lewis`, `bm_daniel`,
`bm_fable` and a `bm_george:0.7+bm_lewis:0.3` blend are in the samples folder as `jarvis_*.wav`. Set `AHMAD_VOICE`
in `voice.env` to change it, using the steps below.

Set the voice in `%LOCALAPPDATA%\Ahmad\voice.env`, then restart the frontend from the repository:
```powershell
# in voice.env:  AHMAD_VOICE=hm_omega+am_michael
powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\install-voice.ps1 -Start
```
If the voice sounds slow, set `AHMAD_SPEED` in `voice.env` (1 is normal, 1.15 is a little quicker, up to 2) and run
the same command.
To make a sample of another voice or blend without using the speaker:
```powershell
& "$env:LOCALAPPDATA\Ahmad\venv\Scripts\ahmad-voice.exe" say "Hello there" -o "$env:TEMP\hello.wav" --voice bm_george
```
## Better options later
- A Malaysian-English voice cloned from consented recordings (XTTS or F5-TTS). These need a GPU to hit the
  latency target, so it's a Phase 2+ question.
- A cloud TTS with a Malaysian male voice reading English (Azure and Google both list Malay voices; untested
  here). That would send every reply off the laptop, which is the owner's call.
