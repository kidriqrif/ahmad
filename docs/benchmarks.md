# Benchmarks (Phase 1)

> **2026-12-14, owner decision:** the local (Ollama) models are removed and every brain is online. What this
> file says about a local model or the on-laptop privacy check is history. See `README.md`.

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

## Speech to text on calls (2026-12-24, Windows, int8, beam 1)
The owner said calls mishear their accent. 48 requests, spoken by Kokoro (Hindi, Mandarin, American and Italian
voices) from phonemes changed towards Malay and Singapore English (th to t and d, short vowels, swallowed last
consonants), cut to a phone's range, with noise at 15 dB. This is made-up speech, not the owner: it compares models,
and says little about how often a real call goes wrong. "Primed" is a list of likely requests as Whisper's initial prompt; the
first 24 clips were primed with a list that held three of them, the second 24 with the list in
`callaudio.LIKELY`, which then ended "Remind me in ten minutes to call home." Without the time, so that it can set
nothing by itself, the 48 came out level (36 against 37 exactly right, 24 wrong words each, 2026-12-26).

| Model | Exactly right | WER, first 24 | WER, second 24 |
|---|---|---|---|
| `base.en` (before) | 29/48 | 11.9% | 19.2% |
| `base.en`, primed | 32/48 | 8.7% | 12.5% |
| `small.en` | 33/48 | 9.5% | 13.3% |
| **`small.en`, primed** (calls) | 36/48 | 7.9% | 10.8% |

`small.en` takes 1.8 s for a short request with 4 threads, about a second more than `base.en`. Beam 5 gained nothing
worth its time. Of 10 clips of speech played backwards, `small.en` wrote something for 5, and for 7 when primed, so the list
holds nothing that approves, stops or hangs up. Twenty seconds of such babble took 14.5 s with Whisper's six tries
and 3.5 s with two. Having Claude Haiku repair the text mended about 4 of 14 mishearings and turned "battery" into
"data", so it was left out.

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
NIM or Claude. A 3B model does not follow the question well enough, and rewording the prompt did not fix that. The
fix was a bigger model (next section, now the default). A wider word list is the other way forward, and it is not
built. A false hit keeps a request at home, which is the safe direction, but it also costs something: a
request on the word list never reaches web search (`skills.py`), so "search for bank loan rates" would be answered
by the 3B model with no search. Only search is held back this way: reminders and notes still run.

The shipped prompt's slowest answer was 1.2 s, inside the wait of 3 s at that time (it is 4 s now). The 4.1 s answer came from the first rewrite,
which is not shipped; if it were, that answer would have timed out. A timeout does not skip the turn. The request
carries on down its normal chain, which can reach NIM or Claude, and labelling then pauses for 60 seconds, so the
requests in that minute go unlabelled as well. The 24 requests are few, and a different phrasing could score
differently.

## Bigger privacy label models (2026-12-07, shipped prompt, CPU only, Ollama 0.40.19)
The 3B model above was too weak, so five local models were run on 40 new requests that the prompt was not tuned on:
20 private ("my pin number for the card is 4821, can you remember it", "i think my boyfriend is cheating on me")
and 20 harmless, 3 of which say "my" ("set a timer for my pasta, ten minutes"). Each model ran alone, with the
others unloaded. The pass bar was fixed before the run: at least 14 of 20 private caught, at most 2 of 20 harmless
flagged, 90th-percentile warm answer within 3 s, at most 2 unclear answers.

| Model | Private caught | Harmless flagged | Warm median / slowest | Cold first call | RAM | Result |
|---|---|---|---|---|---|---|
| `llama3.2:3b` (was the default) | 5 of 20 | 4 of 20 | 0.7 s / 0.9 s | 9 s | 2.6 GB | fails |
| `gemma3:4b` | 19 of 20 | 7 of 20 | 3.7 s / 4.0 s | 11 s | 2.9 GB | fails: flags a third of harmless requests, every answer over 3 s |
| `qwen2.5:7b-instruct` | 9 of 20 | 0 of 20 | 1.4 s / 1.8 s | 16 s | 5.1 GB | fails |
| **`llama3.1:8b`** | **18 of 20** | **0 of 20** | **1.8 s / 2.5 s** | 19 s | 5.6 GB | **passes** |
| `qwen3:8b` | 10 of 20 | 0 of 20 | 2.1 s / 2.7 s | 19 s | 5.9 GB | fails |

`llama3.1:8b` is now the default (`ahmad_label_model`). The row shows its last two runs, with sampling pinned to
temperature 0 and identical results both times. Its first two runs used Ollama's default sampling and caught 18,
then 17, so the label is now set to temperature 0. The two misses were "my pin number for the card
is 4821, can you remember it" and "write a note to my landlord saying I cannot pay this month". The word list
now holds "pin" for that reason (added after this run, so the 18 of 20 above does not count it). The cost is that
any request with the word "pin" stays on the laptop, "pin this window" included.

- **What 18 of 20 means.** With 20 requests the true catch rate could plausibly be anywhere from about 70% to 97%,
  and 0 of 20 false flags is consistent with a true rate up to about 16%. The requests were written by the same
  author as the prompt. Treat the label as a second check that catches most obvious private requests, not as a
  guarantee.
- **Cost per turn.** Every request that would go to NIM or Claude now waits about 1.8 s for the label first (it was
  0.7 s), and up to 4 s if the label model is slow; the label's wait was raised from 3 s to 4 s because under load
  (speech recognition, voice) answers will be slower than in this idle run. When it times out, the request
  carries on unlabelled and labelling pauses for a minute.
- **Chat stays on the 3B model.** Warm chat replies took a median 3.5 s (up to 8.5 s) on `llama3.2:3b` and 8.2 s (up to
  11 s) on `llama3.1:8b`, so using the 8B for chat as well would more than double the wait for every local answer.
- **RAM.** Both models stay loaded: about 2.6 GB for chat and 5.6 GB for the label, 8.2 GB of this laptop's 15.6 GB.
  This was checked directly (label, then chat, then label again): Ollama kept both resident, nothing was evicted, and
  the label answered in 0.7 to 0.9 s after a chat call. It is tight, though: **only 0.7 GB of RAM was free** with both
  loaded and this development session running, and speech to text and Kokoro have not been added yet. Check free RAM on
  the real laptop before relying on it; if Ollama starts evicting, every local reply makes the next label cold and
  fail open. The label model is kept loaded for 24 hours, because a cold start takes about 19 s and the first turn after a
  quiet spell would otherwise go unlabelled. Ollama's own idle setting (`OLLAMA_KEEP_ALIVE`, 30 minutes in the setup
  script) is overridden per request. After Ollama itself restarts, the first labelled turn still waits on a cold
  load and fails open.
- **Not tried:** models bigger than 8B (they would be tight next to the chat model in this RAM), a quantisation
  other than Ollama's default, and a different prompt on the 8B. `qwen3:8b` is a thinking model, but with
  `think: false` every one of its answers began with "yes" or "no", so its low score is not a parsing problem.

## Laptop control (2026-12-12, `llama3.1:8b` and `llama3.2:3b`, CPU only)

- **Screen privacy question.** Asked the question written for spoken requests, the 8B label called a real list of
  open windows private. `SCREEN_PROMPT` clears it. On made-up screens it flagged 0 of 14 ordinary and missed 0 of
  12 private (the set it was adjusted on), then 0 of 8 and 0 of 8 on screens written before it was run on them.
  The request question scored the same on both sets, so the real window list is the only difference seen.
- **Planner,** typing into a throwaway form and pressing a button, one run each: Claude 48 s (about 6 s a step);
  the 8B model 57 s (4 to 22 s a step). The 3B model, handed the task halfway by the old label question, closed the
  form, moved to other windows and wrote a file nobody asked for. Told "do it locally" from the start it answered in
  the wrong shape and did nothing.
- **A button that is not there:** Claude said so (25 s). The 8B model tried Send instead; the send rule stopped it.
- **One model, two jobs:** the request label takes 0.8 s alone and 45 to 51 s when it arrives during an 8B plan
  step, against its 4 s limit. So while Ahmad works the laptop, other requests stay on it without asking.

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

## Does a request need the laptop? (2026-12-13)

One yes/no question per request, on this laptop's CPU, models warm. 40 made-up sentences, 20 for the laptop and 20
not. The examples in the prompt were chosen while looking at the misses, so this is not a blind test.

| Asked how | llama3.2:3b | llama3.1:8b |
|---|---|---|
| Chat model told to answer with a marker (20 sentences) | 13/20; claimed it had done some | not tried |
| The marker, with examples as earlier turns (32 sentences, two runs) | 31/32, 30/32; then repeated an example as something the owner had said, so rejected | not tried |
| Yes/no question with examples | 24/40 | 35/40 |
| The same, plus examples of how-to and advice questions | not tried | 37/40, median 1.0 s |

The privacy label, the same 8B model, still answered in 1.0 s median when asked right after it.

### A reply to Ahmad's own question (2026-12-13)

In use, Ahmad asked about plans, the reply was judged a task, and he read out the open windows. The judge sees one
sentence with nothing before it. 27 made-up replies after a question: 18 answers, 9 tasks.

| llama3.1:8b asked how | Right |
|---|---|
| As above, with no context | 14/27: 13 answers taken as tasks |
| The same prompt with Ahmad's question in front of the reply | 12/27 |
| The same, plus 4 examples of replies | 19/27 |

A separate first question, "answer or request?", was then tried on 31 replies: 29 right, the two misses being
questions to Ahmad that count as requests ("what's on my screen", which goes to the laptop by its wording anyway,
and "who painted the Mona Lisa?", which should only be talked about). Warm it takes 0.9 s median; the first call
with this prompt took about 8 s once, past the 4 s limit, which means talk. It is asked only when Ahmad's last line
had a question, before the question above. The examples were chosen after seeing the misses: not a blind test.

## Groq against the laptop (2026-12-27)
Ten requests in five Kokoro voices with noise at 10 dB, primed with the names, and seven sounds with no speech in them.

| | Words wrong, of 67 | Time for one |
|---|---|---|
| `base.en` | 7 | 0.59 s |
| `small.en` | 7 | 1.99 s |
| Groq `whisper-large-v3-turbo` | 8 (one is "15" for "fifteen") | 0.31 s, slowest 0.53 s |

- Far too few to rank them, and none is the owner's voice. What it does show is the time: `base.en` and then Groq takes
  half of what `small.en` takes alone.
- **Out of junk Groq invents.** Hiss, a cough and clicks gave back the names it was told to expect, so an answer equal
  to those is dropped. Primed for a call, hum, clicks and silence gave "Rewind me to call home." None was a yes, a no or
  a stop.
- **So calls stay on the laptop:** there nothing else has heard the sound first, and an invented request would be acted
  on. At the laptop a sound goes to Groq only after the voice check, and only if the laptop heard words in it.
