# Capability Map: Ahmad Phase 1 (core, safety, laptop voice)

Status: walking skeleton implemented on `agent-staging` (2026-11-30). Plan approved by the owner on 2026-11-29.

Phase 1 is built as a **walking skeleton**: one thin path through every layer, working end to end on this laptop,
before any layer is deepened. Press a hotkey, ask something in English, and Ahmad answers out loud, through the
same policy gate and audit log every later feature will use. Each module then grows in its own PR.

| Module | In the skeleton | Deferred (next PRs) | Spec |
|---|---|---|---|
| `core` | Settings, SQLite store, append-only audit log, halt flag, reminders, approvals and undo tables, on-demand recap from the audit log, `ahmad hear` harness | The recap at a set time (Phase 4) | `SPEC-core.md` |
| `policy` | Kind table, floors, raises, `autonomy.yaml` rules, the gate as the only runner of handlers, every decision audited, approval queue, learning offers, undo journal | `ahmadctl request`, a timed round-up of waiting approvals | `SPEC-policy.md` |
| `intents` | English kill switch matched before any brain, resume, pause/resume autonomy, start fresh, status, brain overrides, rule commands, "what's waiting", undo, approval replies | "Change it to …" | `SPEC-intents.md` |
| `brains` | Claude CLI (no tools, scrubbed env), NIM (token bucket, thinking off), Ollama; rules router with spoken overrides and a fallback footer; routes audited | Labeller model, Claude session resume, `ask_claude` advisor | this file |
| `skills` | Time and date, Singapore weather (Open-Meteo), web search (SearXNG, summarised), reminders and timers, Markdown notes and to-dos in the work folder | Everything that acts for the owner (Phases 3 to 6) | this file |
| `frontend-ipc` | `ahmad run` serving JSON lines on `/run/ahmad/core.sock`, owner uid only, alert subscription | Telegram as a second frontend (Phase 2) | this file |
| `voice` | Owner-side daemon: hotkey trigger, Silero VAD endpointing, faster-whisper with a names hint on hotkey turns, Kokoro by sentence, earcons, barge-in, follow-up window | PipeWire echo cancel, a Malay-accented English voice | this file |
| `wake` | Nothing: the hotkey stands in for the wake word | Custom "Ahmad" wake word, voice enrollment, speaker check | later spec |

## brains (skeleton)
- **Router, rules only.** A spoken override ("use Claude for this", "do it locally") wins, even over the privacy
  rule, because the owner chose the brain out loud. Without one, anything that looks private (passwords, bank,
  medical) goes to the local model only and never leaves the laptop. Planning and other
  long jobs go to Claude first. Everything else goes to NIM first. Each chain falls back to the next brain, and a
  short spoken footer says when that happened.
- **Claude** runs as `claude -p` with no tools, no MCP servers, no session persistence and an environment of only
  `HOME`, `PATH` and locale. The prompt goes on stdin. A test runs the real command builder against a fake
  `claude` and checks that no key reaches it.
- **NIM** has a 40-per-minute token bucket, one retry and thinking turned off. **Ollama** runs `llama3.2:3b` by
  default, because the `qwen3:4b` tag is a thinking model that ignores `think: false` and takes about 20 seconds
  per answer here.

## skills (skeleton)
Each skill is a policy kind with one handler, run only by the gate: `read.time`, `read.weather`, `read.web`,
`self.reminder`, `read.reminders`, `organise.reminders`, `self.note`, `read.notes`, `organise.notes`. Search results are data, never instructions: they go to a
brain with a prompt that says so, and the answer names its source. A search that looks private never reaches
SearXNG: it goes to the router like any other private request, so it stays local unless the owner names a remote
brain. Reminders are stored in UTC and spoken by core
through subscribed frontends. They are held while Ahmad is halted or nothing is listening, and a late one says so.
Notes ("note that …") and to-dos ("add … to my to-do list", "what's on my to-do list", "tick off …") are Markdown
files in `notes/` in the work folder, mode 660 so the owner can edit them too. They keep the words as transcribed,
with case and punctuation. Adding a note or a to-do, and ticking one off, can be undone; an undo leaves a line the
owner has since changed by hand.

## frontend-ipc (skeleton)
JSON lines over a unix socket in `/run/ahmad` (mode 0660, setgid group dir). Only the owner's uid may connect
(`SO_PEERCRED`). The kill switch is handled inline, never queued behind a brain call. A frontend subscribes to
reminders with a `hello` message. A turn counts as a verified speaker unless the frontend marks it unverified, and a
frontend can only lower that.

## voice (skeleton)
- Runs as the owner (a user unit from `ops/install-voice.sh`), never as `ahmad`, in its own non-editable venv.
- Wayland gives apps no global key-release events, so the hotkey is press-to-start. A GNOME keybinding runs
  `ahmad-voice trigger`, and VAD decides when the owner has finished.
- The mic is open only inside a turn. After a reply, it stays open for an 8-second follow-up window. Those turns
  go to core as unverified, so a TV or someone else can't use them to loosen anything.
- `ahmad-voice file IN.wav -o OUT.wav` runs the same pipeline with files instead of devices. Tests and overnight
  checks use files or PipeWire null sinks, never the real mic or speaker.

## Cross-cutting decisions
- **English only (owner decision, 2026-11-29).** Ahmad listens in English and replies in plain English, with no
  Malay or Singlish words. This replaces the earlier three-language plan. The voice should still be a Malay man's.
  Kokoro and Piper ship no such voice, so the skeleton uses a Kokoro male voice and the owner picks from samples.
- **Claude never sees the secrets** (see brains above).
- **Audio stays with the owner.** Mic, speaker and PipeWire live in the owner's session. The voice frontend talks
  to core only through the socket and installs with no root step.
- **Heavy dependencies are an optional `voice` extra.** The deployed core is synced without it and must never
  import numpy or the speech models. A test checks this.
- **The kill switch never waits on a brain.** Its tests run with every brain hanging or failing.
- **No root changes were needed.** `/run/ahmad` is recreated on boot by `/etc/tmpfiles.d/ahmad.conf`.
- **The specs paraphrase the private brief**, never quote it, because the repo is public.

## Pull requests
1. The walking skeleton: everything in the "in the skeleton" column.
2. Then one PR per deepened module: the labeller, Telegram, wake word. (Approvals, undo and rule commands joined
   the skeleton PR overnight on 2026-12-01.)

Each PR goes from `agent-staging` to `main`, gets a CodeRabbit review, and the owner merges.

## Owner input needed
- Pick a voice from the samples in `docs/voices.md`.
- Wake word (later PR): about 15 minutes of recordings, saying the name both ways, plus near misses.
