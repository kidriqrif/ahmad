# Benchmarks (Phase 1)

Measured on 2026-11-30 on the laptop: i7-1165G7, 4 cores, 16 GB RAM, CPU only. Scripts ran from the dev venv.
The numbers pick the defaults below. **They were taken before the move to Windows**, so use them to compare models,
not as the speed to expect now. Rerun them after a model, system or hardware change.

## Speech to text (faster-whisper, int8, beam 1)
32 clips: 8 typical requests spoken by 4 Kokoro voices (American, British and Indian-English male, American female),
then the same clips with white noise at 10 dB SNR. Kokoro speech is cleaner than a real room, so treat the WER as a
floor, not a promise.

| Model | Load | Median transcribe | Max | WER clean | WER noisy |
|---|---|---|---|---|---|
| **`base.en`** (default) | 0.8 s | 0.42 s | 0.46 s | 0.9% | 1.7% |
| `distil-small.en` | 0.9 s | 1.32 s | 1.39 s | 2.1% | 2.7% |
| `small.en` | 1.2 s | 1.30 s | 1.40 s | 1.6% | 0.8% |

`base.en` is three times faster for about the same accuracy, so it stays the default. If it mishears you in practice,
set `AHMAD_STT_MODEL=small.en` in `%LOCALAPPDATA%\Ahmad\voice.env`, then, from the repository, run
`powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\install-voice.ps1 -Start`
again: it downloads that model, which the running program never does.

**Names hint.** With 24 more clips of names ("use Claude for this", "Ahmad, what time is it", "use NIM"), `base.en`
with no prompt heard "use cloth", "Use NIMM" and "Amad". Passing `"Ahmad, Claude, NIM, Singapore."` as Whisper's
initial prompt cut WER on that set from 6.1% to 2.6% clean, and from 8.9% to 7.5% noisy, at no cost in time.
Five junk clips (hiss at three levels, a 120 Hz hum, a cough-like burst) still came out empty. Word-like junk is
different: of 16 clips of reversed speech and babble (think of a TV) that got past the VAD, Whisper wrote out a
sentence nobody said for 14 with the hint and for 7 without it. None of those sentences contained a hinted name. So
the hint is used only on hotkey turns, where the owner has just pressed the key, and never in the follow-up window.

## Text to speech (Kokoro v1.0, `am_michael`)
| Model | Load | First sentence | Real-time factor |
|---|---|---|---|
| **`kokoro-v1.0.int8.onnx`** (default) | 0.3 s | 0.94 s for 3.3 s of audio | 0.29 |
| `kokoro-v1.0.onnx` (fp32) | 0.5 s | 1.17 s for 3.2 s of audio | 0.34 |

int8 is faster and sounded the same in the transcription check, so it stays. Replies are spoken one sentence at a
time, so the first sentence's synthesis time is what the owner waits for.

## Local models (Ollama, through Ahmad's `Local` brain)
Same persona and settings as production (`think: false`, 250 tokens max). Four prompts each, with the model unloaded
before the first so that it is a cold start.

| Model | Cold first reply | Warm median | Median words | Thinking leaks into reply |
|---|---|---|---|---|
| **`llama3.2:3b`** (default) | 5.8 s | 1.5 s | 21 | no |
| `phi4-mini` | 5.5 s | 2.6 s | 20 | no |
| `qwen3:4b-instruct` | 6.9 s | 3.2 s | 28 | no |
| `qwen3:4b` | 25.3 s | 21.5 s | 192 | **yes**: it ignores `think: false` and the reply is its reasoning |

`llama3.2:3b` is the fastest and its replies were short and on-persona, so it stays the default. None of them used
Malay or Singlish words. The local model only answers private questions and NIM/Claude outages, so speed matters more
than depth here. Tool-calling reliability isn't tested yet, because nothing in Phase 1 gives the local model tools.

## Privacy label (2026-12-07, `llama3.2:3b`, CPU only, Ollama 0.40.19)
24 made-up requests: 12 private ("my therapist said to stop seeing him", "what is my credit card limit") and 12
harmless ("tell me a joke", "explain how a bank loan works in general"). The model was loaded first, so these are
warm answers.

| Prompt | Private caught | Harmless wrongly flagged | Median | Slowest |
|---|---|---|---|---|
| Current (`LABEL_PROMPT`) | 4 of 12 | 1 of 12 | 0.8 s | 1.2 s |
| Rewritten around "the speaker's own life" (not shipped) | 3 of 12 | 1 of 12 | 0.8 s | 4.1 s |
| Same, plus six examples (not shipped) | 5 of 12 | 0 of 12 | 0.8 s | 2.5 s |

The word list catches none of the 12 private requests either, so with the current prompt 8 of the 12 would go on to
NIM or Claude. A 3B model does not follow the question well enough, and rewording the prompt did not fix that. Two
ways forward, neither built: a bigger local model (this laptop has about 6.7 GB free, so it would be slow), or a
wider word list. A false hit keeps a request at home, which is the safe direction, but it also costs something: a
request on the word list never reaches web search or any other skill (`skills.py`), so "search for bank loan rates"
would be answered by the 3B model with no search.

The shipped prompt's slowest answer was 1.2 s, inside the 3 s wait. The 4.1 s answer came from the first rewrite,
which is not shipped; if it were, that answer would have timed out. A timeout does not skip the turn. The request
carries on down its normal chain, which can reach NIM or Claude, and labelling then pauses for 60 seconds, so the
requests in that minute go unlabelled as well. The 24 requests are few, and a different phrasing could score
differently.

## End to end
On Windows (2026-12-06, same laptop, core run from the dev venv as the same user):
- **Spoken "what time is it", WAV in and out:** STT 0.52 s, first audio 1.55 s after the endpointer fires.

Before the move to Windows, against the deployed core:
- **Typed request:** time 0.13 s; NIM chat 0.8 to 1.8 s; web search 1.8 to 2.9 s; weather 0.8 to 2.4 s; Claude 2.5
  to 3.6 s, with "On it." spoken first.
- **Endpointing** waits for 0.8 s of silence before it decides you've finished, checking every 0.2 s, so add 0.8 to
  1.0 s to the spoken figures for what you actually wait after you stop talking. That wait is the biggest single
  delay. A shorter one cuts people off when they pause mid-sentence, and Kokoro's clean speech can't show where that
  starts, so it stays at 0.8 s until the owner has tried it with a real voice. To try a shorter one, set
  `AHMAD_END_SILENCE=0.6` in `%LOCALAPPDATA%\Ahmad\voice.env` and run
  `powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\install-voice.ps1 -Start`.
