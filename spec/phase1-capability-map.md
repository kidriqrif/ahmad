# Capability Map: Ahmad Phase 1 (core, safety, laptop voice)

Status: walking skeleton implemented on `agent-staging` (2026-11-30), for Windows 11 only since 2026-12-06. Plan
approved by the owner on 2026-11-29.

Phase 1 is built as a **walking skeleton**: one thin path through every layer, working end to end on this laptop,
before any layer is deepened. Press a hotkey, ask something in English, and Ahmad answers out loud, through the
same policy gate and audit log every later feature will use. Each module then grows in its own PR.

| Module | In the skeleton | Deferred (next PRs) | Spec |
|---|---|---|---|
| `core` | Settings, SQLite store, append-only audit log, halt flag, reminders, approvals and undo tables, on-demand recap from the audit log, `ahmad hear` harness | The recap at a set time (Phase 4) | `SPEC-core.md` |
| `policy` | Kind table, floors, raises, `autonomy.yaml` rules, the gate as the only runner of handlers, every decision audited, approval queue, learning offers, undo journal, `ahmadctl request` | A timed round-up of waiting approvals | `SPEC-policy.md` |
| `intents` | English kill switch matched before any brain, resume, pause/resume autonomy, start fresh, status, brain overrides, rule commands, "what's waiting", undo, approval replies | "Change it to …" | `SPEC-intents.md` |
| `brains` | Claude CLI (no tools, scrubbed env), NIM (token bucket, thinking off), Ollama; rules router with spoken overrides and a fallback footer; a privacy label from the local model; routes and labels audited | Claude session resume, `ask_claude` advisor | this file |
| `skills` | Time and date, Singapore weather (Open-Meteo), web search (SearXNG, summarised), reminders and timers, Markdown notes and to-dos in the work folder | Everything that acts for the owner (Phases 3 to 6) | this file |
| `frontend-ipc` | `ahmad run` serving JSON lines on the named pipe `\\.\pipe\ahmad-core`, owner account only, alert subscription | Reaching the owner away from the laptop (decided, not built: see below) | this file |
| `window` | A chat window for the owner: type to Ahmad, see replies, reminders raise the window | Showing waiting approvals as buttons | `SPEC-window.md` |
| `voice` | Owner-side daemon: global hotkey, Silero VAD endpointing, faster-whisper with a names hint on hotkey turns, Kokoro by sentence, earcons, barge-in, follow-up window | Echo cancellation, a Malay-accented English voice | this file |
| `wake` | Nothing: the hotkey stands in for the wake word | Custom "Ahmad" wake word, voice enrollment, speaker check | later spec |

## brains (skeleton)
- **Router, rules only.** A spoken override ("use Claude for this", "do it locally") wins, even over the privacy
  rule, because the owner chose the brain out loud. Without one, anything that looks private (passwords, bank,
  medical) goes to the local model only and never leaves the laptop. Planning and other
  long jobs go to Claude first, then NIM, then the local model. Everything else goes to NIM, then the local model,
  and never to Claude (owner decision, 2026-12-07: Claude is for the heavy work). Each chain falls back to the
  next brain, and a short spoken footer says when that happened.
- **Claude** runs as `claude.exe -p` with no tools, no MCP servers, no session persistence and an environment cut
  down to an allowlist: what a Windows program needs to find itself, its profile and a temp folder. Only a real
  `claude.exe` on `PATH` is used, never a `.cmd` wrapper, whose arguments would pass through a shell. The prompt
  goes on stdin. A test runs the real command builder against a stand-in and checks that no key reaches it.
- **NIM** has a 40-per-minute token bucket, one retry and thinking turned off. **Ollama** runs `llama3.2:3b` by
  default, because the `qwen3:4b` tag is a thinking model that ignores `think: false` and takes about 20 seconds
  per answer here.

## brains: the privacy label
The word list in the router misses private details that use no listed word ("my therapist said to stop"). So a
request that no override named and the word list passed is first put to the **local model** as one yes/no question,
with a three-token answer and a 3 second wait. A "yes" sends it down the local-only chain, exactly like a word-list hit.

- **It can only add privacy.** A "no", an unclear answer, a failure and a timeout all leave what the word list said.
  A request the word list already calls private, and a request where the owner named a brain, are never put to it.
  Text that tries to talk the model into saying no gains nothing for the same reason.
- **The text stays on the laptop, as long as `ahmad_ollama_url` does.** It is not checked: a remote address there
  sends every request, private ones included, off the device, and the local-only chain uses the same address. This
  is why the labeller is the local model and not the tiny NIM model the brief names: a remote labeller would receive every request, private ones included, before the router could keep
  them home. The audit log records only "private", "clear" or "failed", never the words.
- **After a failure it stays quiet for 60 seconds**, because Windows takes about 2 seconds to refuse a connection
  when Ollama isn't running, and every turn would pay that.
- **Known limits.** The first turn after the model has been idle for 30 minutes usually times out while the model
  loads, so it gets no label. Skills run before routing, so the label never sees them: a web search that the
  word list passes still reaches SearXNG, and a reminder or note is marked private in the history by the word list
  alone, so a later turn to a remote brain can carry it. A 3B model will sometimes say "yes" to something harmless;
  that request then gets a local answer, with no footer. **Measured on 2026-12-07** (24 made-up
  requests, `llama3.2:3b` on this CPU-only laptop, see `docs/benchmarks.md`): a warm answer takes 0.4 to 1.2 s,
  but it caught only 4 of 12 private requests, and the word list caught none of those 12. Do not rely on
  the label to keep a private request at home.

## skills (skeleton)
Each skill is a policy kind with one handler, run only by the gate: `read.time`, `read.weather`, `read.web`,
`self.reminder`, `read.reminders`, `organise.reminders`, `self.note`, `read.notes`, `organise.notes`. Search results are data, never instructions: they go to a
brain with a prompt that says so, and the answer names its source. A search that looks private never reaches
SearXNG: it goes to the router like any other private request, so it stays local unless the owner names a remote
brain. Reminders are stored in UTC and spoken by core
through subscribed frontends. They are held while Ahmad is halted or nothing is listening, and a late one says so.
Notes ("note that …") and to-dos ("add … to my to-do list", "what's on my to-do list", "tick off …") are Markdown
files in `notes/` in the shared work folder, so the owner can edit them too. They keep the words as transcribed,
with case and punctuation. Adding a note or a to-do, and ticking one off, can be undone; an undo leaves a line the
owner has since changed by hand.

## frontend-ipc (skeleton)
JSON lines over the named pipe `\\.\pipe\ahmad-core`. Its access list names only SYSTEM, core's account and the
owner, and remote clients are rejected. Core reads who is calling from Windows after the first line and answers only
`AHMAD_OWNER`, not even its own account. A frontend checks that core's account made the pipe before it sends
anything, so no other account's program can pose as core. It also accepts a pipe made by its own account, for a
core run by hand during development: a program already running as you could pose as core, and could open the mic
itself. The kill switch is handled inline, never queued behind a brain
call. A frontend subscribes to reminders with a `hello` message. A turn counts as a verified speaker unless the
frontend marks it unverified, and a frontend can only lower that.

## voice (skeleton)
- Runs as the owner, never as `ahmad`: installed by `ops/install-voice.ps1` into its own non-editable venv and
  started at sign-in.
- The daemon registers a global hotkey (Win+Alt+A). Windows reports the press, not the release, so it is
  press-to-start and VAD decides when the owner has finished.
- Audio goes through the Windows wave functions via `ctypes`, so the voice frontend needs no audio library.
- The mic is open only inside a turn. After a reply, it stays open for an 8-second follow-up window. Those turns
  go to core as unverified, so a TV or someone else can't use them to loosen anything.
- `ahmad-voice file IN.wav -o OUT.wav` runs the same pipeline with files instead of devices. Tests and unattended
  checks use files or a stand-in driver, never the real mic or speaker.

## Cross-cutting decisions
- **English only (owner decision, 2026-11-29).** Ahmad listens in English and replies in plain English, with no
  Malay or Singlish words. This replaces the earlier three-language plan. The voice should still be a Malay man's.
  Kokoro and Piper ship no such voice, so the skeleton uses a Kokoro male voice and the owner picks from samples.
- **Claude never sees the secrets** (see brains above).
- **Windows only (owner decision, 2026-12-06).** Ahmad targets Windows 11. There is no second platform to keep
  working.
- **Audio stays with the owner.** Mic and speaker live in the owner's session. The voice frontend talks to core
  only through the pipe and installs without administrator rights.
- **Heavy dependencies are an optional `voice` extra.** The deployed core is synced without it and must never
  import numpy or the speech models. A test checks this.
- **The kill switch never waits on a brain.** Its tests run with every brain hanging or failing.
- **The specs paraphrase the private brief**, never quote it, because the repo is public.

## Pull requests
1. The walking skeleton: everything in the "in the skeleton" column.
2. Then one PR per deepened module: the chat window (done 2026-12-07), wake word. (Approvals, undo and rule commands joined the skeleton PR
   overnight on 2026-12-01, and the labeller on 2026-12-06 at the owner's request.)

Each PR goes from `agent-staging` to `main`, gets a CodeRabbit review, and the owner merges.

## Owner input needed
- **Reaching you away from the laptop (decided 2026-12-07, not built).** "Call my phone if it needs my input" needs
  an outside service and a way to take your answer back, which makes the phone a second frontend with its own
  trust question. The owner dropped Telegram, asked Claude to choose, and said every service must be free: a push
  from a free service first, a real call only if a free way exists, and a phone "yes" never approves a risky action. To build it, the owner installs the phone
  app and gives Ahmad its keys. Details: `spec/SPEC-computer-control.md`, under "Reaching the owner".
- Voice: chosen on 2026-12-07 (`hm_omega+am_michael`, see `docs/voices.md`). The owner can change it any time.
- Wake word (later PR): about 15 minutes of recordings, saying the name both ways, plus near misses.
