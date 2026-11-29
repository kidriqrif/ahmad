# Ahmad's voice

The plan is a young Malay man's voice speaking plain English. **No free local TTS ships one.** Kokoro (used here)
and Piper have American, British and Indian-English male voices, and none sound Malay. Until a better option turns
up, pick the closest from the samples below.

## Listen and pick
Samples are on this laptop in `~/ahmad-voice-samples/` (not in the repo). Every one says the same three lines,
and Whisper `small.en` transcribed every one word for word, so they're all clear enough. It's down to taste.

| Voice | Accent | Notes |
|---|---|---|
| `am_michael` | American | Current default. Warm, a little slow (9.3 s for the test lines) |
| `am_adam`, `am_echo`, `am_eric`, `am_liam`, `am_onyx`, `am_puck`, `am_fenrir`, `am_santa` | American | `am_eric` is the quickest (6.8 s) |
| `bm_daniel`, `bm_fable`, `bm_george`, `bm_lewis` | British | |
| `hm_omega`, `hm_psi` | Indian English | Closest to a Southeast Asian accent, but not Malay |
| `hm_omega+am_michael` | blend, 50/50 | Softens the Indian accent |
| `hm_omega:0.6+am_onyx:0.4` | blend | Deeper |
| `hm_psi+bm_george` | blend, 50/50 | |

Kokoro can blend any voices: `name:weight+name:weight` (equal weights if you leave them out).

## Switch
```
echo 'AHMAD_VOICE=hm_omega+am_michael' >> ~/.config/ahmad/voice.env
systemctl --user restart ahmad-voice
```
To try one without the speaker: `~/.local/share/ahmad/venv/bin/ahmad-voice say "Hello there" -o /tmp/x.wav --voice bm_george`.

## Better options later
- A Malaysian-English voice cloned from consented recordings (XTTS or F5-TTS). These need a GPU to hit the
  latency target, so it's a Phase 2+ question.
- A cloud TTS with a Malaysian male voice reading English (Azure and Google both list Malay voices; untested
  here). That would send every reply off the laptop, which is the owner's call.
