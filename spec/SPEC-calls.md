# SPEC: Two-way phone calls (Ahmad speaks on the call and listens to the owner)

Status: stages 0 to 2 are built, with the failure pause of section 10. Stage 3 is the live test.
The owner can also call Ahmad (owner, 2026-12-23; section 3.1): built. On the first real call
(2026-12-23) Telegram delivered the call, and the child hung while it loaded its voice (section 4.1, fixed).
Decided 2026-12-21 (owner: "i want 2 way calling"): the call is two-way. The owner's conversation change of the
same day also applies: no stop words on a call, no turn limit, and a spoken yes can approve the one approval
Ahmad has just asked (sections 2, 6 and 8). The owner also approved downloading `py-tgcalls` and `ntgcalls`.
The ring-only behaviour of 2026-12-20 is described in "Calling the owner" in `spec/SPEC-computer-control.md`.
Verified facts about the two libraries, and what is still unverified, are in `spec/SPEC-calls-api-notes.md`:
read that file before writing any code that touches them.
Module map: `spec/phase1-capability-map.md`. Commands, layout, code style and secrets rules are inherited from
`spec/SPEC-phase0.md`.

## 1. Objective
When the owner answers the ring that Ahmad places for an approval, Ahmad says the alert sentence, reads the first
approval question still waiting, and then talks with the owner. He listens to each spoken reply and answers it
out loud, and reads the approval question again when the owner did not answer it. Each reply is turned into text
and handled as a turn that is not verified: a turn can do what a text can do, and a spoken yes can approve only
the approval Ahmad has just asked (section 6). Everything else stays as it is: when the call cannot be made
two-way, the owner gets exactly what they get today, a ring plus the text alert.

Success looks like this:
- The owner answers, hears the alert and then the approval question in Ahmad's voice, says "no", and that
  approval is rejected and Ahmad says so.
- The owner says "stop everything" on the call and Ahmad says it is only taken at the laptop or by text, and the
  call goes on. Nothing halts (section 6.2).
- The owner says "yes" to the approval Ahmad has just asked, and that approval is approved (section 6.3). A "yes"
  that answers any other question approves nothing.
- With the `calls` extra missing, the models missing, the child unable to start, or media not connecting, the
  owner gets the plain ring and the text, and the failure is audited with a fixed reason code.
- No transcript is ever written to the audit log, `core.log` or any file. What Ahmad says on the call can be heard
  by anyone near the owner's phone (section 8).

## 2. Decisions (owner and design, 2026-12-21)
These are decided. Do not re-open them.

1. **The call runs in a child process that core starts for each call** (`python -m ahmad.core.callproc`), under
   the same `ahmad` account, with a hard time limit after which core kills it. Core and child talk by JSON lines
   on the child's standard input and output (section 4). Text to speech (Kokoro), speech to text
   (faster-whisper) and `pytgcalls` all live in the child, so the models and the native library are in memory
   only while a call is running. (Since 2026-12-23 one light child also waits for the owner's call all the time:
   it holds the native library and the ringer session, but no models. Section 3.1.) Audio never touches the disk.
2. **Exactly one process holds the ringer's Telethon session at a time.** Two connections with one session
   make Telegram invalidate it for good (`AuthKeyDuplicatedError`), and the owner would have to log the ringer
   in again. So while two-way calling is on, every use of the ringer session, including the plain ring, goes
   through one place that holds `ringer.lock` for as long as a process holds the session (section 7.3).
3. **Ahmad talks.** He speaks the fixed lines of `ahmad/core/calltext.py`, and for an answer the text that the
   assistant wrote for the owner's turn, model text included (owner, 2026-12-21). A private answer is
   spoken too (owner, 2026-12-23; section 6.2). If the call ends before an
   answer is spoken, the answer is held on the laptop as a text answer is (section 6.5). Limits: 420 seconds
   (7 minutes) in all, 15 seconds of silence with no turn running, and no cap on the number of turns.
4. **The owner's spoken reply is a turn that is not verified** (`verified=False`, `call=True`). It can do what
   a text can do, and it can control the laptop without the `computer.by_text` switch (owner, 2026-12-21). A
   spoken "yes" approves only the approval Ahmad has just asked, while it is still waiting (section 6.3),
   and never one about email, which waits for the key. Any other "yes" approves nothing, and a spoken "no" rejects that approval. The caps from the ring stay: 3 rings
   for each approval, one call in any 10 minutes, and a busy calendar means no call.
5. **Fallback is today's behaviour**: ring only, the text alert always goes out (it is sent before any ring),
   and the failure is audited with a fixed reason code, never server text. Fallback never means a second ring.
6. **Privacy**: the call code never writes a transcript to the audit log, `core.log` or any file, only timings and
   counts. What a request does is stored and audited like any other request (a rule keeps the words that set it).
   The words Ahmad speaks are not written anywhere either, but they are said aloud on the call (section 8).
7. **A new optional extra `calls`** pins `py-tgcalls==3.0.1` and `ntgcalls==3.0.7` and adds faster-whisper,
   kokoro-onnx and numpy. The release script syncs it. The speech-to-text model files are copied by an
   owner-run step into a shared folder and verified against pinned hashes (section 11).
8. **A conversation (owner, 2026-12-21).** There are no stop words on a call: a stop word gets the fixed line
   `no_stop` and nothing halts. A goodbye phrase ends the call. Each turn runs as its own tracked task and
   finishes even if the owner hangs up or the time limit comes, and its answer is held on the laptop if it could
   not be spoken. An approval question that the owner did not answer is read again once. The owner chose this
   knowing the privacy cost (section 8).

## 3. Behaviour: one call, step by step
The numbers are in section 5. "Core" is `ahmad.server` plus `ahmad.core.callctl`; "child" is
`ahmad.core.callproc`.

1. `Server.send_alerts` sends the text alert first, as today, and decides that a ring is due
   (unchanged rules: ring only when `alerts >= 1` or the approval is not urgent, `rings < RING_MAX`, and so on).
2. `Server.ring_owner` runs its unchanged checks in the unchanged order: approvals still waiting, not halted,
   no ring within `ALERT_EVERY`, calendar free (`owner_is_free`). It then stamps `ring.last` and adds one to
   `approvals.rings` for every approval that is due, exactly as today, before anything is placed.
3. If two-way calling is usable (`callctl.usable(s)`: `AHMAD_CALLS` on, the ringer configured, the `calls`
   extra importable, the speech models prepared, and no run of failed calls pausing it: section 10,
   "Systematic failures"), `ring_owner` calls `callctl.place(...)` instead of
   `ringer.ring(...)`. Otherwise it calls `ringer.ring` as today and nothing below happens.
4. `callctl.place` takes `ringer.lock` and starts the child with a minimal environment (section 8). It reads
   the child's first event within `READY_SECONDS`.
5. The child builds its Telegram client from the ringer settings with updates switched on, connects, checks
   that the session is signed in, seeds the owner's peer into the session, and starts `PyTgCalls`. At the same
   time a thread loads Whisper and Kokoro and renders the opening lines, so everything the call needs is ready
   before the phone rings. When all of that has succeeded the child sends `ready`. If any of it fails, the
   child ends with a code (section 10) before it has asked Telegram to ring anything.
6. Right after `ready` the child sends `ringing` and places the call (`play`, waiting up to `RING_SECONDS` for
   an answer). `ringing` is the point of no return: from this event on, the owner's phone may ring, so core
   never runs the plain ring for this slot. Core audits `call placed`.
7. The owner answers and media connects: the child sends `connected`. Core audits `call answered`, and opens the
   conversation (section 6.5): it sends `{"say": "alert_urgent" or "alert_calm", "listen": false}`, then the
   first approval question still waiting (section 6.3) as `{"speak": <text>, "listen": true}`. If none waits, it
   sends `{"say": "sorted", "listen": true}` instead. The urgent line is used when any approval due in this ring
   is urgent, the calm one otherwise (the same choice `notify.push` makes).
8. The child speaks the line or the text (section 5), sends `spoke` (with the key, or `speech` for a `speak`), then
   stays silent for `SETTLE_SECONDS` (it does not listen to its own echo), then listens for one utterance: up to
   `SILENCE_SECONDS` for the owner to start, up to `LISTEN_MAX_SECONDS` for one utterance, ending after 0.8 s of
   silence. It sends `heard` with the transcript, or `silence` when nobody spoke.
9. Core handles `heard` as in section 6.2, as one turn (section 6.5), and sends the reply: `{"say": <key>}` for a
   fixed line, or `{"speak": <text>}` for an answer, with `"listen": true` on the last line of the reply. Steps
   8 and 9 repeat with no cap on the number of turns. An empty transcript, or an echo of Ahmad's own words, gets
   `didnt_catch`, and counts as a turn.
10. On `silence` with no turn running, or on a goodbye phrase (section 6.2), core sends `{"say": "goodbye"}` and
    then `{"hangup": true}`. At the soft limit, `soft_limit()` = `MAX_CALL_SECONDS - SPEAK_WAIT_SECONDS` = 400 seconds
    after `connected`, core starts to close: it sends `{"say": "result_later"}` first if a turn is still running, then
    `goodbye`, then `hangup`. Each closing line is waited for up to `SPEAK_WAIT_SECONDS` (20 s). If a long text is still
    playing at that moment, core does not wait: it hangs up at once and holds the text not yet heard. A `hangup` with
    no `say` before it stops every `speak`, or the listening, at once; a `say` is always finished first. The child hangs
    up, disconnects and sends `ended`, then exits. The child also enforces `MAX_CALL_SECONDS` (420 s) on its own clock
    as a backstop and then ends with `max_time`. No stop word ends the call, and nothing halts Ahmad from the call
    itself (section 6.4).
11. If the owner hangs up first, the child sends `ended` with `owner_hung_up` and exits. A turn still running
    is finished and its answer is held on the laptop if it could not be spoken (section 6.5). If the owner does
    not answer, declines, or is busy, the child sends `ended` with `no_answer`, `declined` or `busy`.
12. Core audits `call ended` with the reason, the seconds and the number of owner turns (the audit field is
    `exchanges`), releases `ringer.lock`, and `ring_owner` finishes with the same `rang` audit row as today.
    `place` writes `call ended` in a `finally` block, so a call that is cancelled still leaves its end row. A
    failure at any point is mapped by section 10. A halt from anywhere else (the laptop, a texted kill word, the
    window) cancels the call task, and `place` kills the child (sections 4.1 and 6.4).

### 3.1 The owner calls Ahmad (owner, 2026-12-23)
The owner calls the ringer account from their own Telegram account. (A bot cannot be called.) The same switch,
`AHMAD_CALLS`, turns it on.

1. While `callctl.can_answer(s)` is true and Ahmad is not halted, `Server.answer_loop` keeps one child waiting,
   started with `--answer`. The pause after failed calls (section 10) does not count here. The child connects,
   sends `ready` and waits with no time limit. It has not loaded the speech models, so it is light.
2. When Telegram reports a call from the owner's user id, the child tells Telegram that the call has arrived, sends
   `incoming`, and only then loads the models: the owner hears it ring meanwhile. A call from anyone else is ignored:
   it is not picked up, refused or audited.
3. Core writes `call received`. If Ahmad is halted it hangs up. From here on the task is tracked, so a halt hangs up,
   and every time limit of section 5 counts from this moment.
4. The child picks up and sends `connected`. Core sends `hello` with `listen: true`, and from there the call is the
   dialogue of section 3, with the same rules: a turn is not verified, and a yes approves only what Ahmad has just
   asked on this call. No approval is read out at the start, so a first "yes" approves nothing.
5. If the owner hangs up before Ahmad picks up, the child leaves and never calls back. pytgcalls would do that by
   itself (`play()` places a call when none is waiting), so the child takes away its means of placing one.
6. After a start, core waits `ANSWER_FIRST` (15 s) before the first child. That is longer than `EXIT_GRACE_SECONDS`, so a
   child left by a core that crashed is gone by then (a test pins this). After a call, core waits `ANSWER_PAUSE` (3 s) and starts the next child. A wait that breaks off by itself (no
   internet, the ringer not signed in) is tried again after `ANSWER_RETRY` (60 s), and leaves one `not taking calls`
   row until the reason changes or a call comes in.

A ring for an approval goes first: `ring_owner` stops the waiting child and only then calls (section 7.3). While the
owner is on the phone with Ahmad there is no ring, and it does not count as one; the text still goes out.

### 3.2 The owner texts "call me" (owner, 2026-12-23)
A text to the bot that is, as a whole, a plain request to be called (`intents.is_call_me`) makes Ahmad call the owner. `Server.call_me` starts the
call and `Texting` sends back its answer at once: calling, already on a call, calls not available, or stopped.

- The owner asked, so the calendar check, the gap between rings, the 3 rings of an approval and the pause after failed
  calls do not apply. One call at a time: `Server.calling` and `on_call` block a second one, and a ring for an approval.
- `callctl.place` gets no approvals. It opens with `hello`, and a first "yes" approves nothing, as in section 3.1.
- It never falls back to the plain ring, which would say nothing. If the call fails, the bot says so by text. If the
  owner does not pick up, nothing more happens.
- A wording it misses goes to the chat brain, which is told (`CALL_HINT`) to answer with what to type.
- Only the owner's own account can text the bot, and only the owner's own number is ever called.

### 3.3 A call at a set time (owner, 2026-12-26)
"Call me at 7", "wake me up at 6 30" or "ring me on Friday at 9 about the dentist", said, typed, texted or on a call.
It is a row in `reminders` with `call` set, read by the same parser as a reminder, so it is listed, cancelled and
undone like one. It is refused when asked if calls are not set up (`callctl.can_answer`), and `ahmadctl` cannot set
one. It can repeat like a reminder ("wake me up every weekday at 6 30"), but only when set by key press, by text or on a
call: a guest or a television must not make the phone ring every day, nor bring such a call back with "undo that". Each ring is a row of its own, so a crash, a halt
or a missed one does not end the repeat. `ahmadctl` can set no reminder that repeats either, as it cannot cancel one.

- `Server.ring_due` runs beside the reminders and needs no window. The row is marked before anything is tried, so it
  is due once. While halted nothing happens; more than 15 minutes late there is no ring, only a missed line on the
  laptop.
- While it rings the row has `call=2`. If core ends then, the next start keeps the line for the laptop and does not
  ring again. An older release reads a planned call out at the laptop, as a reminder, and does not ring.
- `callctl.place` gets no approvals and `why`: what Ahmad says first, then he listens. The approval ring caps, the
  calendar check and `ring.last` are not used.
- If a call is going on, it rings when that one is over, up to the same 15 minutes.
- If calls are off, the call fails or nobody picks up, one text says he tried (without the
  reason) and the line is kept for the laptop. A reason that was not heard through is kept too.

## 4. The child process and the protocol between core and child

### 4.1 Process rules
- Command: `[sys.executable, "-P", "-X", "utf8", "-m", "ahmad.core.callproc"]` (`-P` keeps the shared work folder,
  which the owner's programs can write to, off the import path), started with
  `asyncio.create_subprocess_exec`, `stdin=PIPE`, `stdout=PIPE`, `stderr=DEVNULL`,
  `creationflags=CREATE_NO_WINDOW`, `cwd=s.ahmad_work` (or the home folder if it is missing), and the minimal
  environment of section 8. Core never stores or logs the child's stderr.
- The child never opens the SQLite database. Core is the only writer of audit rows.
- Standard output is the protocol and nothing else. At startup the child saves the real output with
  `os.dup(1)`, then `os.dup2(2, 1)`, so a stray `print` or a write by native code goes to standard error
  (which core discards) and cannot corrupt the protocol. The protocol is written to the saved copy.
- Standard input is moved off fd 0 in the same way (fd 0 becomes `NUL`), or the speech libraries hang as they load
  while the thread below waits on the pipe (seen on the first real call, 2026-12-23).
- Standard input is read by a thread that puts each line on an asyncio queue. **End of input means hang up**:
  if core dies, the pipe closes and the child ends the call and exits.
- The child also keeps its own clock and exits by itself at `HARD_LIMIT_SECONDS` after it started (with `--answer`:
  after the owner called; and a waiting child whose input has ended is gone within `EXIT_GRACE_SECONDS`).
  `HARD_LIMIT_SECONDS` (570) plus `EXIT_GRACE_SECONDS` (10) and 5 seconds is shorter than `ALERT_EVERY` (600), so
  a child that outlives a crashed core can never overlap with the next ring (a test pins this).
- Core's limits: `READY_SECONDS` for the first event, `HARD_LIMIT_SECONDS` for the whole child. At the hard
  limit core calls `kill()`, waits up to `EXIT_GRACE_SECONDS`, and records `hard_limit`.
- A halt cancels every task that `Assistant.track` holds, which includes the call task and its running turn
  (`Assistant.halt`). `callctl.place` then calls `kill()` on the child in
  a `finally` block without waiting for anything else, and writes `call ended` with `halted`. The phone call
  ends abruptly and Ahmad says nothing, which is correct for a halt that came from outside. The same
  `finally` covers a timeout of the `wait_for` that wraps `place`.

### 4.2 Messages (one JSON object per line, UTF-8, LF, at most 4096 bytes, unknown fields ignored)
Core to child:

```json
{"say": "alert_urgent", "listen": false}
{"speak": "<text of an answer>", "listen": true}
{"say": "goodbye", "listen": false}
{"hangup": true}
```

Each line has exactly one of `say`, `speak` and `hangup`. `say` is a KEY in `calltext.LINES`. The child looks the key
up in its own copy of the table. An unknown key is refused: the child sends `{"event": "refused", "what": "say"}`,
says nothing, and carries on. `speak` is the text of an answer that the assistant wrote for the owner's turn. It is
spoken as it is and never stored, logged or put in an error. It must not be blank and must be at most
`MAX_SPEAK_CHARS` (900) characters; a `speak` that breaks this is a `ProtocolError` in `decode_command`, which never
quotes the text. Core sends free text in no other command.

`callctl.pieces` makes every `speak` text: it drops control characters and anything with no letter or digit, and packs whole sentences up to 900 characters, so a line of plain text fits `MAX_LINE_BYTES` with the JSON around it (at most 4 bytes per character: the only JSON escapes left are for quote and backslash, 2 bytes each). Core never sends a longer `speak`.

Child to core:

```json
{"event": "ready", "v": 1}
{"event": "ringing"}
{"event": "incoming"}
{"event": "connected"}
{"event": "spoke", "key": "alert_urgent"}
{"event": "spoke", "key": "speech"}
{"event": "heard", "text": "no", "seconds": 1.4}
{"event": "silence"}
{"event": "refused", "what": "say"}
{"event": "ended", "reason": "owner_hung_up", "seconds": 61.2}
```

- `heard.text` is cut to `MAX_HEARD_CHARS` (500). It lives in core's memory for one turn and is never logged.
- `ended` is always the last line. `seconds` is the time from `connected` (0 when never connected).
- `ready` means the child has everything a call needs: Telegram connected and signed in, the owner seeded,
  `PyTgCalls` started, and the models loaded. `ringing` means it is about to ask Telegram to ring.
  With `--answer`, `ready` comes before the models are loaded, and `incoming` (the owner is calling) stands in the
  place of `ringing`.
- A command without `listen` means `listen: false` (the decoder fills it in).
- Reason codes the child may send: `owner_hung_up`, `declined`, `busy`, `no_answer`, `ring_failed`,
  `not_signed_in`, `not_configured`, `media_failed`, `max_time`, `hangup_by_core`, `models_missing`,
  `audio_failed`, `internal_error`. The code is the only thing about a failure that ever leaves the child:
  never an exception message, because those can carry server text or the owner's access hash. Before
  `ringing` the child can only send `not_signed_in`, `not_configured`, `models_missing`, `audio_failed` or
  `internal_error` (a failed import of `pytgcalls` is `internal_error`).
- Codes only core assigns. When the child never sent `ended`: `child_start_failed` (the process did not start),
  `ready_timeout` (no `ready` within `READY_SECONDS`, or no `connected` within `READY_SECONDS` + 2 x `RING_SECONDS`
  after `ringing` or `incoming`; killed), `child_died_early` (it exited before `ringing`),
  `child_died` (it exited after `ringing`), `hard_limit`, `halted`, `protocol_error`.
  When core itself ended a healthy call, it records its own reason instead of the child's `hangup_by_core`:
  `silence` (the owner said nothing, with no turn running) or `said_bye` (the owner said goodbye).
  `speech` is the key of a `spoke` after a `speak`; it is never a key of `calltext.LINES`.
- `callproto.decode_event` validates the event name, the field types and the reason code. A line that fails is a
  `protocol_error`: core sends `{"hangup": true}`, waits `EXIT_GRACE_SECONDS`, then kills. It returns the known
  fields only (an unknown field is dropped, not passed on), cuts a `heard.text` over `MAX_HEARD_CHARS` instead of
  refusing it, and refuses an `ended` whose reason is one that only core assigns. `MAX_LINE_BYTES` counts the LF.
  A `ProtocolError` has a fixed text and never quotes the line, because a line can hold a transcript.
  `callproto.decode_command` checks that exactly one of `say`, `speak` and `hangup` is present, that `say` is text,
  and that `speak` is text that is not blank and at most `MAX_SPEAK_CHARS` long. An unknown `say` key is for the
  child to refuse.

## 5. Audio, pacing and limits
- **Outgoing** (Ahmad to the owner): Kokoro makes 24 kHz float32. It is converted to signed 16 bit little
  endian mono PCM (`ahmad.voice.audio.to_pcm`) and sent with `send_frame(owner, Device.MICROPHONE, chunk)` in
  chunks of 10 ms (480 bytes). The chunks are paced on a monotonic clock with a head start of at most 200 ms,
  never faster, so a long line cannot flood the connection. The fixed lines are rendered once per call and cached
  by key, so repeated lines cost nothing. A `speak` text is rendered each time it is spoken, and is never cached
  or logged.
- **Incoming** (owner to Ahmad): `record()` asks for 16 kHz mono. `StreamFrames` updates are filtered with
  `filters.stream_frame(Direction.INCOMING)` only (not by device), and the handler only puts the bytes on a
  queue. `ahmad.voice.audio.from_pcm` turns them into float32 chunks for `Ears.capture`, which already does
  the voice-activity detection (Silero, shipped inside the faster-whisper wheel) and the end-of-speech cut, and
  `Ears.transcribe(audio, LIKELY)`, primed with likely requests (none of which can approve, stop or end anything), does the speech to text with the existing phantom filter. No new
  recognition code is written.
- **Half duplex.** While Ahmad speaks, and for `SETTLE_SECONDS` after, the queue is drained and thrown away.
  There is no barge-in. The owner's phone may or may not cancel echo (unverified): this design works either way.
- **Constants** (module `ahmad/core/callproto.py`; changing one is a code change with a test, not a setting):

| Name | Value | Meaning |
| --- | --- | --- |
| `RING_SECONDS` | 30 | how long the child waits for an answer (equals `ringer.RING_SECONDS`, a test pins it) |
| `READY_SECONDS` | 45 | core waits this long for `ready` |
| `MAX_CALL_SECONDS` | 420 | from `connected` to hang-up: 7 minutes in all |
| `SILENCE_SECONDS` | 15 | the owner has this long to start talking (and the call ends after it, with no turn running) |
| `LISTEN_MAX_SECONDS` | 20 | longest single utterance |
| `SETTLE_SECONDS` | 0.3 | silence after Ahmad stops speaking (0.7 until 2026-12-23: it cut the start off quick replies on a real call) |
| `HARD_LIMIT_SECONDS` | 570 | child's whole life, enforced by both sides; must hold `READY_SECONDS + RING_SECONDS + DIAL_SLACK_SECONDS + MAX_CALL_SECONDS + EXIT_GRACE_SECONDS` (section 13) |
| `DIAL_SLACK_SECONDS` | 30 | time after `RING_SECONDS` for the key exchange and media after the answer (in `ahmad.core.callproc`, child only) |
| `SPEAK_WAIT_SECONDS` | 20 | the most core waits for a closing line to be spoken before it hangs up |
| `STILL_SECONDS` | 20 | while a turn runs, `still_on_it` is said each time it has run this long (20, 40, ...) |
| `MAX_SPEAK_CHARS` | 900 | longest free text of one `speak` command |
| `EXIT_GRACE_SECONDS` | 10 | between a hangup request and `kill()` |
| `MAX_HEARD_CHARS` | 500 | transcript cut |

## 6. What Ahmad says, and how a spoken reply is handled

### 6.1 The fixed lines (`ahmad/core/calltext.py`)
| Key | Words |
| --- | --- |
| `alert_urgent` | Hey, it's Ahmad. I've got something urgent for you. |
| `alert_calm` | Hey, it's Ahmad. I've got a quick one for you. |
| `hello` | Hey, it's Ahmad. What do you need? (the owner called him) |
| `sorted` | Never mind, that one's been answered already. Anything else? |
| `on_it` | Sure, give me a moment. (same as `assistant.ON_IT`) |
| `still_on_it` | Still working on it. |
| `result_later` | I'm still working on that. I'll leave the result on the laptop. |
| `text_later` | I'm still working on that. I'll text you the result. |
| `no_stop` | I only take that one at the laptop or by text. |
| `didnt_catch` | Sorry, I didn't catch that. |
| `goodbye` | Goodbye. |

These are the only lines sent by key. An answer is spoken as `speak` text (section 6.2). The module
imports nothing heavy, so core and child share it. The lines are not tied to the wording of `notify` or `texting`.
No line may contain a name, a number, a time or an action, so that a line is safe to say on a call that someone else
may overhear.

**Echo safety.** If the owner's speaker plays Ahmad's voice back into the microphone, the transcript could be one of
Ahmad's own lines or a piece of what he has just said. No line may match any intent: no stop phrase (`intents.is_kill`)
and no yes or no phrase (`intents.match_reply`). A test checks every line and every sentence of it. Some lines say "the
laptop", which `intents.is_computer` reads as a request to work the laptop; the echo rule in section 6.2 keeps them from
being acted on. The one-word line `goodbye` is left out of that rule, since an owner says that word too.

### 6.2 Handling an owner turn (`callctl._heard`)
Each owner utterance is checked in this order, and the first row that fits decides. Every turn is `verified=False`,
`call=True`, `texted=False`. A phantom ("you", "thank you", "okay") arrives from the child as an empty text. "bye" does not. "okay" stays a
phantom because Whisper also makes it out of noise, and a made-up "okay" would approve something: say "yes".

| The owner said | Core does | Ahmad says |
| --- | --- | --- |
| nothing, or only punctuation, or a phantom | nothing | `didnt_catch` |
| a stop word (`intents.is_kill`) | nothing: never passed to `hear`, and nothing is halted | `no_stop`; the call goes on |
| an echo: the transcript equals one of Ahmad's own lines or one of their sentences (the set built from `calltext.LINES`, one-word lines left out), or it is a run of consecutive words of the text Ahmad has just said (`self.said`) and has 4 or more words (`self.said` is emptied when a line is sent by key, so the same words said again after `didnt_catch` get through), or it is a yes phrase that the open approval question itself contains | nothing; not handed to `hear` | `didnt_catch` |
| a whole utterance in the goodbye set `_BYE` (after `intents.normalise`): "bye", "bye bye", "goodbye", "good bye", "ok bye", "okay bye", "thats all", "that is all", "nothing else", "hang up", "talk to you later" | nothing | `goodbye`, then hang up; reason `said_bye` |
| anything else | a turn task (section 6.5) calls `Assistant.hear(text, verified=False, trace=trace, call=True)` | the reply, spoken as `speak` text |

A short "leave it" or "no" is never an echo: it is not a yes phrase and has fewer than 4 words, so it reaches the
assistant and rejects the approval just read out. A yes phrase is an
echo only when the approval question itself contains it; an "okay" in the answer spoken before the question does not
count.

The reply text is what `hear` returns for the turn, spoken as it is, model text included (owner, 2026-12-21).

**A private answer is spoken too (owner, 2026-12-23).** From 2026-12-22 until then such an answer was held for the
laptop, but the owner calls from away, and the word list caught nearly every answer about the screen. Texts still keep
private answers off Telegram. Earlier private turns are left out of the history a call turn sees, except those of the
same call, which that phone has already been given (`trace["call"]` marks them). Private turns from before the call, from
an earlier call, or from the laptop or a text during it stay out; a text sees no private turn. An approval question
is always read out.

**On a trusted phone (owner, 2026-12-30; `Assistant.phone_trusted`, the default)** the call counts as the owner, so
the refusals and rewordings below do not apply. After a yes, and when nothing else waits, Ahmad may offer to stop
asking about that kind; the next yes or no answers it. What he writes for Laree on a call is
texted too. Whatever this document says is texted needs the bot (`notify.configured`): without it the call goes as on any
other phone, with `result_later` and with unheard answers held at the laptop.

A
refusal is spoken as the refusal: saving a name, saving or listing personal facts, the email skill, resuming, relaxing a rule, turning on text control and
a request to stop asking are refused on a call, as they are by text. The mail refusal is replaced by a call sentence
(`_CALL_LINES`). `on_it` is spoken with `listen` false when the assistant yields its ON_IT line, unless the call is
already closing. A turn that raises is audited as `core.error` with the exception class only; Ahmad says that something
went wrong (held for the laptop if the call is over), and the call goes on.

### 6.3 Which approvals a spoken yes or no can answer
- Only level 3 actions enter the `approvals` queue (`Gate.run` queues only when the level is 3), so every approval here
  is level 3.
- A texted yes, and a yes to an offer, are refused as before: `Assistant._reply` returns `YES_UNVERIFIED` when
  `verified` is false. A call turn is never verified, so a call reaches an approval only by the exception below.
- **A spoken yes approves the approval Ahmad has just asked, and only that one, while it is still waiting** (owner,
  2026-12-21). `hear(..., call=True)` accepts a yes for `("approval", id)` only when `Assistant.open` is that approval,
  which the call set when it read the question (section 7.4). A yes to any other approval, or to an offer, is refused.
  Ordinary talk with "okay" or "sure" approves nothing, because no approval question is open. There is no speaker
  check (section 15, item 3).
- **A spoken no rejects the approval just asked**, with `Gate.reject`, which works for any waiting approval.
- **They are asked oldest first, and those about email last** (the opening asks only about those of its own ring). A
  yes to one about email needs the key, so asked first it would keep the owner from the others. That yes is refused
  and leaves the question open, so a no can still reject it. Otherwise it stays queued for the laptop.
- A reply counts as an answer only when `Assistant.open` is set to the question just asked. As at the laptop, a
  turn that is not a yes or no closes the question; Ahmad reads it again once after answering (section 6.5). While
  it still waits, a bare yes or no that comes later is not acted on: it has the question read again, as the
  first answers may have been misheard.

### 6.4 A stop word on a call, and a halt from outside
- A stop word spoken on a call halts nothing. Core speaks `no_stop` and the call goes on (section 6.2). Stop words
  work as before at the laptop and by text.
- A halt from outside the call (the owner says stop at the laptop, a texted stop word, the window) cancels every
  tracked task, including the call task and the running turn. `place`'s `finally` kills the child and audits
  `call ended` with `halted`, and Ahmad says nothing. The cancelled turn holds nothing. Text that was already
  computed but not yet spoken (queued in a `speak` and not heard through) is held on the laptop, as in section 6.5.
  `ring_owner` already swallows that cancellation and writes no `rang` row; that stays.
- While halted, `ring_owner` never starts a call (`is_halted` is its second check), so no new call can open after a halt.

### 6.5 Turns and the conversation
- After `connected`, the call opens as in section 3, step 7. Then each owner utterance runs as one turn. A turn is a
  task that `Assistant.track` holds, separate from the call's own coroutine. While it runs, the call keeps reading the
  child's events and its clocks. A turn does not hold `ringer.lock` (section 7.3).
- The reply is spoken as one or more `speak` commands: the answer is cut by `callctl.pieces` into whole sentences of at
  most `MAX_SPEAK_CHARS` characters each, control characters and parts with no letter or digit are dropped, and
  `listen` is true only on the last command. A question read again follows the answer in the same run of commands.
- A turn still running after 20 seconds makes Ahmad say `still_on_it`, and again every 20 seconds while it runs
  (`STILL_SECONDS`).
- If the owner did not answer the approval question Ahmad last read, but asked something else (a turn that is not a yes
  or no and did not ask a new question), Ahmad answers that and then reads the question again. Each question is read
  again at most once. As at the laptop, a turn that is not a yes or no closes the question.
- If the owner hangs up, or the time limit comes, while a turn is running, the turn still finishes. If the call is
  still up, its answer is spoken; otherwise the answer is held on the laptop as a reminder, the same way a text answer
  is, as `Answer to your call: ` followed by the answer.
- Held on the laptop: a turn's answer that was not heard through (its text was queued in `speak` and not spoken when the
  call ended), and a turn that finishes after the call ended. For an answer that saw `about.md` or came from the
  laptop, only a request to press the key and ask for it is held: anybody can be at the laptop. A trusted phone
  that can be texted gets every answer it did not hear as a text (`notify.PhoneOnly`), and nothing is held at the laptop. A question that was only read out is not held.
- At the soft limit, `soft_limit()` = `MAX_CALL_SECONDS - SPEAK_WAIT_SECONDS` = 400 seconds after `connected`, core
  closes the call (section 3, step 10): it says `result_later` (`text_later` to a trusted phone that can be texted) if a turn is still running, then `goodbye`, and hangs up
  with reason `max_time`. The turn keeps running and is held as above. If a long text is still playing at that moment,
  core does not wait for the closing lines: it hangs up at once and holds the text not yet heard.
- Silence: when `SILENCE_SECONDS` (15) pass with no speech and no turn running, Ahmad says `goodbye` and hangs up with
  reason `silence`.
- The call writes nothing about the words it hears or says. `Assistant.hear` writes what it writes for a text, as
  before (section 9).
- Limit: a turn task lives in memory only. If core exits before a finished turn's answer is spoken or held, the answer
  is lost (section 15, item 10).

## 7. Module changes in the existing code

### 7.1 `ahmad/core/ringer.py` (exactly what changes)
- The module text and the docstring of `ring` say "never speaks, never listens". Reword: `ring()` still never
  speaks and never listens and is the plain ring; two-way calling lives in `ahmad.core.callproc`.
- `_lock` becomes the public `lock` (one `asyncio.Lock`). `ring` keeps taking it. A new
  `async def ring_locked(s, *, client_factory=None, wait=RING_SECONDS)` is the body of `ring` for a caller that
  already holds `lock` (asyncio locks are not reentrant), and `ring` becomes `async with lock: await
  ring_locked(...)`. `callctl.place` uses `ring_locked` for the fallback ring (section 10).
- `_client(s)` becomes the public `client(s, *, listen=False)`, passing `receive_updates=listen`. Everything else
  about the client stays (`StringSession`, `connection_retries=1`, `request_retries=1`, `timeout=10`, the
  Telethon logger set to critical). The child calls `client(s, listen=True)`.
- A new `def owner(s) -> tuple[int, int]` returns the owner's user id (`int(notify.chat_of(s))`) and
  `s.telegram_ringer_owner_access`, so the child can seed the owner into the session. It raises
  `RingFailed("the ringer is not set up")` when `configured(s)` is false.
- `ring` still checks `configured(s)` before it takes the lock, so a ring that cannot work never waits for a
  call that is running. `ring_locked` checks it again, because the fallback ring calls it directly. Inside
  `ring_locked` the local variable that held the client is renamed, because `client` is now the module's own
  function.
- `login` and `main()` (the `login` and `ring` commands) are unchanged. `RingFailed` and its fixed messages are
  unchanged.

### 7.2 `ahmad/server.py`
- `ring_owner(ids)` keeps every check and every audit row. Only the lines that place the call change: it is
  `callctl.place(...)` when `callctl.usable(self.s)`, else `ringer.ring(self.s)`. The call still goes through
  `self.a.track(call)`, with the call coroutine created by `asyncio.ensure_future` exactly as today (section
  6.4 depends on it). The wait is `RING_TIMEOUT` (90 s) for the plain ring and
  `callproto.HARD_LIMIT_SECONDS + callproto.EXIT_GRACE_SECONDS + 5` for a call.
- When `callctl.enabled(self.s)` is true but `callctl.usable(self.s)` is false, `ring_owner` writes one
  `call unavailable` audit row (section 9) with the reason from `callctl.unavailable_reason`, then rings the plain
  way. When two-way calling is off it writes nothing extra.
- `ring_owner` passes `urgent` (true when any due approval is urgent) and `self.hold`.
- At start, when `callctl.enabled(s)` or the bot is set up (voice notes need the model too), `serve()` starts `callctl.prepare(s)` in a thread (section 11). A failure
  is logged with a fixed reason and leaves `usable` false: the owner gets the plain ring.

- `answer_loop` waits for the owner's calls (section 3.1). `ring_owner` cancels that wait, and waits until its child
  is gone, right before it places a call. It does nothing while the owner is on a call they made themselves.

### 7.3 One holder of the session
`callctl.answer` holds `ringer.lock` for as long as its child waits or talks, which is nearly always. So whoever wants
to ring must cancel it first.
`callctl.place` is the only code that decides between the child and the plain ring, and it does so under
`ringer.lock`: it takes the lock, starts the child, and releases the lock only after the child has exited (or
been killed and awaited). The fallback ring runs inside the same lock through `ringer.ring_locked`, and only
under the exact rule of section 10 (the child never sent `ringing`, and it has exited and been awaited). So
core's own Telethon session and the child's are never open together. A turn still running after the child has exited holds no lock and never reaches the ringer (section 6.5).
Limit: the lock is inside core. The
owner's terminal commands (`python -m ahmad.core.ringer login` and `ring`) run in another process and do not
see it, so the owner must not run them while a call may be in progress, and with `AHMAD_CALLS` on not while Ahmad
runs at all, because a child is always waiting. It is listed in section 15.

### 7.4 `ahmad/assistant.py`
Add `Assistant.offer_waiting(self) -> bool` (set `self.open = ("approval", id)` for the oldest waiting
approval and return whether there was one) and make `whats_waiting` use it. `Assistant.waiting(call=True)` gives
the order for a call (section 6.3).

Two-way calls add a `call` flag (owner, 2026-12-21):
- `Assistant.hear(text, verified, trace=None, texted=False, call=False)`. The call always passes `verified=False`
  and `texted=False`. With `call=True`:
  a. `_may_laptop` is true, whatever `computer.by_text` says;
  b. `_reply` accepts a yes for `("approval", id)` (section 6.3). A yes for `("offer", kind)` stays
     `YES_UNVERIFIED`. Resume, relaxing a rule, text control, name, facts and mail stay refused, as before;
  c. ON_IT yields as it does for a text, in both places (`chain[0] == "claude"` and before the laptop plan);
  d. private turns are left out of the history, as they are for a text, except those of the same call: callctl passes
     a mark of the call as `trace["call"]`, and each history entry keeps it;
  e. `_reply` does not propose learning: `offer_due` is not asked and `offered` is not called.
  f. the chat prompt says a call is going on, that the laptop can be worked now with no key, and that email waits
     for the laptop (`Assistant.abilities`; owner, 2026-12-24: "the tele call sometimes forgets its own
     capabilities"). Every chat prompt lists what Ahmad can do, whatever the persona file says. "What can you do" gets
     an answer without the key and the email (`skills.CAN_DO_AWAY`), by text too.
- `Gate.ask(approval, call=False)`: with `call=True` the text is "I want to {summary or 'do something new'}. I'm
  asking because {WHY}. If you leave it, nothing happens. What do you say?". Every approval question read out on a
  call (the skill's `needs_approval`, the "Next one." of `_reply`, `whats_waiting`, `undo`) uses `call=True`, and
  where it sets `self.open` it also writes `trace["asked"] = id` when `trace` is not None.
- The `is_kill` check inside `hear` is unchanged; `callctl` stops stop words before they reach it.

### 7.5 `ahmad/core/config.py` and `ahmad.env.example`
Add `ahmad_calls: bool = False` (`AHMAD_CALLS`; only `1`, `true`, `t`, `yes`, `y` or `on`, in any case, turn it
on, and blank, unset or anything else means off, so a typo never stops core) and a property
`speech_dir -> self.ahmad_work / "speech-models"`. Add a commented `#AHMAD_CALLS=1` to `ahmad.env.example`.

### 7.6 `ahmad/core/studio.py`
`ensure_models(source, target)` gets an optional third parameter `files`, so the Whisper files reuse the same
copy-then-hash code. Its default is `None`, which means `MODEL_FILES` read when the function is called (a default
of `files=MODEL_FILES` would be fixed when the function is defined, and the existing test replaces
`studio.MODEL_FILES` afterwards). Nothing else changes.

## 8. Security and privacy rules
Always:
- Every spoken word is either a key of `calltext.LINES`, looked up by key in the child, or the `speak` text of an
  answer that the assistant wrote for the owner's turn.
- A call turn is `verified=False`, `call=True` and `texted=False`, always.
- Core is the only writer of audit rows and the only process that opens the database.
- The child gets the same scrubbed environment that Claude's child process gets: `brains.scrubbed_env()`,
  which keeps only the names in `brains.CHILD_ENV` (`PATH`, `PATHEXT`, `SYSTEMROOT`, `SYSTEMDRIVE`, `WINDIR`,
  `COMSPEC`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `USERNAME`, `APPDATA`, `LOCALAPPDATA`, `PROGRAMDATA`,
  `PROGRAMFILES`, `TEMP`, `TMP`), plus exactly two more: `HF_HUB_OFFLINE=1` and `PYTHONUTF8=1`. `callctl` does
  not define a second list. This is enough for the child to find the secrets file: `importenv.env_path()` is
  `Path.home() / ".ahmad" / "ahmad.env"`, and `Path.home()` comes from `USERPROFILE` (or `HOMEDRIVE` plus
  `HOMEPATH`), and `Settings.ahmad_work` comes from `PROGRAMDATA`. A test starts the child with exactly this
  environment and a throwaway home folder and checks that `Settings()` finds the file. No key is passed in the
  environment or on the pipe: the child reads the ringer settings from the same env file core reads. The child
  therefore holds the ringer session in its memory for the length of a call (the waiting child: all the time), and the session is as secret as it
  is today (never printed, logged, written or put in an error).
- The child loads the models only from core's own copy in `s.models_dir`, which was hash-checked after copying.
- The child registers exactly two update handlers (incoming frames, hang-up), and with `--answer` two more (a call from
  the owner, for pytgcalls and to tell Telegram it has arrived). Only a child started with `--answer` picks up a call,
  only one from the owner's user id, and such a child can never place one. The child never sends or reads a message, never joins anything, and runs no command. With updates on, the
  ringer account will receive whatever Telegram sends it; everything except those two handlers is ignored.
- The child sets the `pytgcalls` and `telethon` loggers to critical (they log the owner's access hash and every
  update), and sets `PyTgCallsSession.notice_displayed = True` before `start()`, which skips a banner on standard
  output and an outbound request to GitHub.
- The child connects the client and checks `is_user_authorized()` itself before `PyTgCalls.start()`, because
  pytgcalls would otherwise let Telethon ask for a phone number on standard input, which is the protocol pipe.
- Core records only fixed reason codes, seconds and counts.
- Privacy cost, which follows from the decision to speak answers: anyone near the owner's phone can hear them.
  That includes private ones (section 6.2). The approval question is always read out. The call audio runs through Telegram. Spoken words are not
  written to disk, the audit log or `core.log`. An answer that cannot be spoken before the call ends is held on the
  laptop as a reminder (section 6.5).

Ask first (the owner decides, nothing here may be done without it):
- Raising `MAX_CALL_SECONDS`, or any cap, or ringing more often.
- Adding any message to `calltext.LINES` that holds a name, number, time or action.

Never:
- Write a transcript to the audit log, `core.log`, a file, an error message or a trace.
- Pass free text from core to the child, except as the `speak` text of an answer for the owner's turn.

- Approve a level 3 action by voice, except the one approval Ahmad has just asked on a call (section 6.3).
- Let two processes hold the ringer session, or start a second child while one runs.
- Start the child from anything but `callctl.place` and `callctl.answer`, or let a model start a call. The owner's own
  words may (sections 3.2 and 3.3).
- Store the child's standard error, or put an exception message in an audit row (use the fixed code).
- Download a model at run time. The child runs offline.
- Override Do Not Disturb or the calendar check, or ring more than the caps allow, except when the owner asks for a call (sections 3.2 and 3.3).

## 9. Audit rows
Kind `message.owner`, written by core with the same actor as today's `rang` row. `detail` never holds a
transcript, a key, a name or server text.

| Decision | When | `detail` |
| --- | --- | --- |
| `call placed` | the child sent `ringing` | `approvals` (the ids, as the `rang` row has them) |
| `call received` | the owner called: the child sent `incoming` | none |
| `not taking calls` | the wait for a call broke off by itself (written once for each new reason) | `reason`: a code from section 4.2 or the type of an error |
| `call answered` | the child sent `connected` | none |
| `call ended` | the child sent `ended`, or core ended it | `reason` (a code from section 4.2), `seconds` (whole seconds from `connected`), `exchanges` (the count of owner turns) |
| `call unavailable` | `ring_owner` found two-way calling switched on but not usable | `reason`: `not_installed`, `models_missing`, `prepare_failed` or `recent_failures` (section 10, "Systematic failures") |

Today's `rang` and `ring failed` rows are written exactly as they are now by `ring_owner`. A turn handled from
a transcript writes whatever `Assistant.hear` writes for a text (the request's own audit rows, the gate's
decisions), because it is the same code. `callctl` writes nothing else about the words.

## 10. Failures and fallback
"Plain ring" means `ringer.ring_locked`, run inside the same lock. It is today's ring and nothing more. The text
alert has already gone out and is never affected.

**The exact rule.** `callctl.place` runs the plain ring if and only if all three are true:
1. the child has exited and been awaited (or was never started), so nothing else holds the ringer session;
2. core never received a `ringing` event, so the owner's phone was never asked to ring for this slot;
3. the reason for the end is in `callproto.FALLBACK_REASONS`, the set `{child_start_failed, ready_timeout,
   child_died_early, internal_error, models_missing, audio_failed, protocol_error}`.

Every other reason before `ringing` (`not_signed_in`, `not_configured`, `halted`) does not fall back. After
`ringing` nothing ever falls back, whatever the reason, because the ring count for this slot is already used up
and the phone may already have rung. A test runs every code in `CHILD_REASONS | CORE_REASONS`, once before
and once after `ringing`, and checks that the plain ring runs exactly for the set above and only before it.

| What happens | Reason code (`call ended`) | Plain ring afterwards? |
| --- | --- | --- |
| `AHMAD_CALLS` off | none | n/a: today's code path, no call rows |
| `calls` extra not installed, or core's model copy failed | `call unavailable`: `not_installed`, `models_missing` or `prepare_failed` | yes, by `ring_owner` (no child exists) |
| two calls in a row ended before `connected` with `ring_failed`, `media_failed` or `child_died`, the latest less than 6 hours ago | `call unavailable`: `recent_failures` | yes, by `ring_owner` (no child exists) |
| the child cannot be started (`OSError`) | `child_start_failed` | yes |
| the child exits before `ringing`, or sends no `ready` in time (import blocked, Smart App Control, crash) | `child_died_early` or `ready_timeout` (killed) | yes |
| the child's own startup failed before `ringing` (a failed import, a model that will not load, no audio) | `internal_error`, `models_missing` or `audio_failed` | yes |
| core sees a malformed line before `ringing` | `protocol_error` (hangup, then kill) | yes |
| the ringer is not signed in or not configured | `not_signed_in` or `not_configured` | no: the plain ring would fail the same way; `place` raises `RingFailed`, audited as `ring failed` |
| a halt before `ringing` | `halted` (killed) | no: halted means no ring |
| Telegram or pytgcalls refuses the call request or the key exchange | `ring_failed` | no (counted, see "Systematic failures"); `place` raises `RingFailed`, audited as `ring failed` |
| the owner declines, is busy, does not answer | `declined`, `busy`, `no_answer` | no: the phone already rang |
| the owner answers but media never reaches connected | `media_failed` | no (counted) |
| the child dies after `ringing` | `child_died` | no (counted when it died before `connected`) |
| the owner hangs up | `owner_hung_up` | n/a |
| 7 minutes in all (420 seconds after `connected`) | `max_time`: core's soft limit (400 seconds, `soft_limit()`) says `result_later` if a turn is still running, then `goodbye`; the child's backstop at 420 seconds | n/a |
| nothing rang and none of the rows above fits (for example `hard_limit` before `ringing`) | the code as it is | no: `place` raises `RingFailed("the call did not start")`, so the row is `ring failed`, not `rang` |
| 15 seconds of silence with no turn running, or a goodbye phrase | `silence`, `said_bye` (core's own reasons) | n/a |
| the child still alive at `HARD_LIMIT_SECONDS` | `hard_limit` (killed) | no |
| a halt after `ringing`, from outside the call | `halted` (killed) | no |
| core sees a malformed line after `ringing` | `protocol_error` | no |

Every failure writes `call ended` with its code (or `call unavailable` before a child exists). `callctl.place`
raises `ringer.RingFailed` (with one of that class's fixed messages, or one of two added by `callctl`: "the call
was refused" for `ring_failed` and "the call did not start" for every other reason that ended a call before
`ringing`) only when the owner's phone never rang
(`not_signed_in`, `not_configured`, `ring_failed`, or the plain ring itself failing), and returns an `Outcome`
otherwise, so the `ring_owner` rows stay truthful: `rang` after a call that rang, `ring failed` after one that
did not.

**Systematic failures (built; `callctl.FAILURE_REASONS`, `FAILURE_LIMIT`, `COOL_DOWN_SECONDS`).** A
failure after `ringing` never falls back, so a fault that hits every call (for example Telegram rejecting the
protocol description pytgcalls sends) would otherwise stop every ring while the text alerts still go out. To
prevent that, `callctl` counts how the calls end:
- A call that ends **before `connected`** with `ring_failed`, `media_failed` or `child_died` is a counted
  failure. These three never fall back, and the reasons that do fall back (`FALLBACK_REASONS`) are never counted,
  because they already degrade to the plain ring. A `child_died` after `connected` is not counted.
- A call that **reaches `connected`** sets the count to zero, however it ends afterwards (a hang-up, `silence`,
  `max_time`, a dead child).
- Every other ending (`declined`, `busy`, `no_answer`, `halted`, `hard_limit`, `protocol_error`, and so on)
  leaves the count as it was: it says nothing about whether media can flow. So "in a row" means with no
  connected call between the failures, not with nothing else between them. A halt cancels `place` and is never
  counted.
- When the count reaches `FAILURE_LIMIT` (2), `callctl.unavailable_reason` returns `recent_failures` for
  `COOL_DOWN_SECONDS` (6 hours) from the latest counted failure, so `usable` is false and the existing path of
  `ring_owner` (section 7.2) writes one `call unavailable` row with that reason and rings the plain way. Every
  ring in those 6 hours is a plain ring: a plain ring uses up no state and clears nothing. The text alerts, the
  3-ring cap, the 10-minute spacing, the calendar check and the halt rules are not touched.
- After the 6 hours the count is still at the limit, so the next ring is a call again and acts as a probe: if it
  fails again the plain ring is used for another 6 hours, and if it connects the count is cleared.
- The count is two module variables in `callctl`, like the result of `prepare`: it lives in the core process, is
  read without changing it (`ring_owner` asks twice per ring), and is forgotten when core restarts. It is not
  kept in the database, because `usable` takes no database and a restart is a fair moment to try again.

## 11. Dependencies and models (owner-run steps are marked)

### 11.1 Python
New optional extra in `pyproject.toml`, pinned because a native library is involved:

```toml
calls = [
    "py-tgcalls==3.0.1",
    "ntgcalls==3.0.7",
    "faster-whisper>=1.2.1",
    "kokoro-onnx>=0.6.1",
    "numpy>=2.5.5",
]
```

`uv.lock` is regenerated (`uv lock`) and reviewed: expect `aiohttp` and its helper packages (see the API notes)
to appear. Licence note for the owner: `py-tgcalls` and `ntgcalls` are LGPL 3.0 or later; Ahmad only imports
them unmodified for private use. `ops/ahmad-release.ps1` changes `uv sync --locked --python 3.12 --no-dev --extra
video` to also pass `--extra calls`. `tests/test_voice_imports.py` is extended: core (`ahmad.server`, `callctl`, `calltext`,
`callproto`, `callmodels`) must not import `numpy`, `faster_whisper`, `kokoro_onnx`, `onnxruntime`, `pytgcalls`
or `ntgcalls`.

### 11.2 Models and where they live
| Set | Source (owner side) | Shared folder | Core's own copy (what the child loads) |
| --- | --- | --- | --- |
| Kokoro (2 files) | `%LOCALAPPDATA%\Ahmad\voice` | `work\speech-models` | `s.models_dir` (`~/.ahmad/models`) |
| Whisper `small.en` (4 files) | the owner's Hugging Face cache | `work\speech-models\faster-whisper-small.en` | `s.models_dir\faster-whisper-small.en` |
| Silero voice detector | none: `silero_vad_v6.onnx` ships inside the faster-whisper 1.2.1 wheel | | |

Pinned hashes. Kokoro's two are the existing `studio.MODEL_FILES`. Whisper's four were computed on 2026-12-24
over the files in the owner's cache (snapshot `d1d751a5f8271d482d14ca55d9e2deeebbae577f` of
`Systran/faster-whisper-small.en`):

| File | Bytes | SHA-256 |
| --- | --- | --- |
| `config.json` | 2657 | `666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae` |
| `model.bin` | 483545366 | `62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a` |
| `tokenizer.json` | 2128466 | `929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df` |
| `vocabulary.txt` | 422309 | `ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf` |

The Silero file, for the record (not copied): `silero_vad_v6.onnx`, 1245151 bytes, SHA-256
`4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2`; it comes with the pinned wheel.
The table lives in `ahmad/core/callmodels.py`, which is plain Python so core can use it.

### 11.3 The owner-run copy (a new step `calls` in `ops/ahmad-setup.ps1`)
The owner runs `ahmad-setup.ps1 calls` once, as the owner, because only the owner can read their own
`%LOCALAPPDATA%` and Hugging Face cache. The step:
1. Finds the Whisper snapshot folder in `%USERPROFILE%\.cache\huggingface\hub\models--Systran--faster-whisper-small.en\snapshots\*`
   (the folder with `model.bin`). If it is missing it says so in plain words and stops: it never downloads a
   model.
2. For each of the four files: copies the CONTENT (the cache files are links, so `Copy-Item` on the resolved
   target) to `work\speech-models\faster-whisper-small.en\<name>.part`, hashes the copy with
   `Get-FileHash -Algorithm SHA256`, compares it with the pinned table, and renames it into place only when it
   matches. A mismatch deletes the part file and fails the step. This is the pattern `Get-VoiceFile` in
   `ops/install-voice.ps1` uses ("a file is only left in place if it matches the pinned hash").
3. Does the same for the two Kokoro files from `%LOCALAPPDATA%\Ahmad\voice` into `work\speech-models`.
4. Prints what it did. `work\speech-models` belongs to the owner, and `ahmad` can only read it. The step makes it
   with that access list in one go and refuses one that someone else made, so `ahmad` cannot put a link in the way
   and have the owner write somewhere else.
A test (`test_setup_calls_hashes_match_python`) checks that the hashes in the script equal the tables in
`callmodels.py` and `studio.py`, and that the file stays plain ASCII like the other scripts.

### 11.4 What core does with them (`callctl.prepare`, run at start)
Core cannot trust the shared folder (the owner can write there), so it copies from it into its own folder and
loads only from its own copy, exactly as `videos.py` does for Kokoro:
`callmodels.prepare(s)` runs `studio.ensure_models(s.speech_dir, s.models_dir)` for Kokoro and
`studio.ensure_models(s.speech_dir / WHISPER_DIR, s.models_dir / WHISPER_DIR, WHISPER_FILES)` for
Whisper. Each copy goes to a `.part` file, is hashed, and replaces the target only when the hash matches. It
runs in a thread (`asyncio.to_thread`), is skipped when the files are already in place, and a failure makes
`callctl.usable` false with a fixed reason (`models_missing` or `prepare_failed`), never the exception text.

## 12. Modules, signatures and build order
Stages 0 to 2 are built (section 12.2). The interfaces below include the 2026-12-21 conversation change (`speak`,
`call=`, the new constants). Where the code still has the older behaviour, this document governs. A module must not import another module's heavy dependencies at import time: only `callaudio` and `callproc` may import
`numpy`, `faster_whisper`, `kokoro_onnx`, `telethon` (for the client) or `pytgcalls`.

### 12.1 Modules

Public names only; private helpers (leading underscore) are not listed. Heavy imports stay in `callaudio`,
`callproc` (through `callaudio`) and the telephony code of `callproc.open_phone`.

```python
# ahmad/core/callproto.py   standard library only; imported by core and by the child
PROTOCOL_VERSION = 1
RING_SECONDS = 30; READY_SECONDS = 45; MAX_CALL_SECONDS = 420; SILENCE_SECONDS = 15
LISTEN_MAX_SECONDS = 20; SETTLE_SECONDS = 0.3
HARD_LIMIT_SECONDS = 570; EXIT_GRACE_SECONDS = 10; MAX_LINE_BYTES = 4096; MAX_HEARD_CHARS = 500
MAX_SPEAK_CHARS = 900; SPEECH_KEY = "speech"
CHILD_REASONS: frozenset[str]     # codes the child may send (section 4.2)
CORE_REASONS: frozenset[str]      # codes only core assigns, including silence and said_bye
FALLBACK_REASONS: frozenset[str]  # the only reasons that may lead to the plain ring, and only before "ringing" (section 10)
class ProtocolError(ValueError): ...   # a fixed text; never quotes the line
def encode(msg: dict) -> bytes                # one compact JSON line ending in LF; ValueError over MAX_LINE_BYTES
def decode_event(line: bytes) -> dict         # child -> core; validates names, types and reason codes
def decode_command(line: bytes) -> dict       # core -> child; exactly one of say, speak, hangup; a missing "listen" becomes False
```

```python
# ahmad/core/calltext.py    standard library only
LINES: dict[str, str]                         # section 6.1: the fixed lines Ahmad says on a call (answers are speak text)
def line(key: str) -> str                     # KeyError on an unknown key
def opening_key(urgent: bool) -> str          # "alert_urgent" or "alert_calm"
```

```python
# ahmad/core/callmodels.py  standard library plus ahmad.core.studio (which imports numpy lazily)
WHISPER_DIR = "faster-whisper-small.en"
WHISPER_FILES: dict[str, str]                 # name -> SHA-256 (section 11.2)
def prepare(s: Settings) -> None              # blocking; copies and verifies both sets; raises studio.Failed
def ready(s: Settings) -> bool                # all six files are in s.models_dir (no hashing; prepare did it)
```

```python
# ahmad/core/callaudio.py   child only; numpy, faster_whisper and kokoro_onnx are imported inside
END_SILENCE_SECONDS = 0.8
class Voice:
    def __init__(self, models: Path, voice: str) -> None     # loads Mouth and Ears: blocking, run in a thread
    def render(self, key: str) -> bytes                      # 24 kHz s16le mono PCM for calltext.line(key); cached
    def speak(self, text: str) -> bytes                      # the same for free text; never cached or logged
    async def listen(self, pcm_in: asyncio.Queue[bytes], *, start_timeout: float, max_seconds: float) -> str | None
        # None means silence; "" means speech that was a phantom or empty; cut to MAX_HEARD_CHARS
```

```python
# ahmad/core/callproc.py    the child: python -m ahmad.core.callproc
TICK = 0.1; CLEANUP_SECONDS = 4; DIAL_SLACK_SECONDS = 30; TRANSCRIBE_SLACK_SECONDS = 10
CHUNK_SECONDS = 0.01; CHUNK_BYTES = 480; HEAD_START_SECONDS = 0.2; HEARD_BACKLOG = 3000
OPENING_KEYS = ("alert_urgent", "alert_calm", "hello"); ANSWER_KEYS = ("hello",)
class CallFailed(Exception):
    reason: str                                # a code from callproto.CHILD_REASONS
class Phone(Protocol):                         # the only thing that talks to Telegram and ntgcalls
    heard: asyncio.Queue[bytes]                # incoming 16 kHz s16le mono, filled by the frame handler
    hung_up: asyncio.Event                     # set by the hang-up handler or a lost connection
    async def incoming(self) -> None           # wait until the owner calls (--answer)
    async def dial(self) -> None               # place the call, or pick up the one that came in; return when media is connected; raise CallFailed
    async def send(self, pcm: bytes) -> None   # one 10 ms chunk
    async def hang_up(self) -> None
    async def close(self) -> None
async def open_phone(s: Settings) -> Phone     # connects, checks authorisation, seeds the owner, starts PyTgCalls
async def run(s: Settings, *, commands: asyncio.Queue[bytes | None], emit: Callable[[dict], None],
              open_phone=open_phone, voice=None, clock=time.monotonic, answer=False) -> str   # returns the ended reason
def main() -> int                              # wires stdin, the saved stdout, logging; the process entry point
# inside: _Call (one call: watchdog, reader of commands and the dialogue run side by side), _Writer, _pump, _hard_stop
```

```python
# ahmad/core/callctl.py     core side; imports no speech, telephony or Telegram-call module
SPEAK_WAIT_SECONDS = 20                        # the most core waits for a closing line to be spoken
STILL_SECONDS = 20                             # how often a long task says that it is still going
FAILURE_REASONS: frozenset[str]; FAILURE_LIMIT = 2; COOL_DOWN_SECONDS = 6 * 60 * 60   # section 10
@dataclass
class Outcome: reason: str; seconds: int; exchanges: int; connected: bool   # exchanges = owner turns
class Child(Protocol):                         # what place() needs from a process (a fake in tests)
    async def readline(self) -> bytes          # b"" at the end
    def send(self, line: bytes) -> None
    def kill(self) -> None
    async def wait(self) -> int
Spawn = Callable[[Settings], Awaitable[Child]]
def enabled(s: Settings) -> bool               # AHMAD_CALLS on and ringer.configured(s)
def unavailable_reason(s: Settings) -> str | None   # None when usable; else "not_installed", "prepare_failed", "models_missing" or "recent_failures"
def usable(s: Settings) -> bool                # enabled(s) and unavailable_reason(s) is None
def can_answer(s: Settings) -> bool            # the same, but "recent_failures" does not count
async def prepare(s: Settings) -> None         # callmodels.prepare in a thread; remembers the result
def child_env() -> dict[str, str]              # {**brains.scrubbed_env(), "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1"}
async def spawn(s: Settings, *args: str) -> Child   # the real process
async def spawn_waiting(s: Settings) -> Child  # the same with --answer (section 3.1)
def pieces(text: str) -> list[str]             # an answer as "speak" texts: whole sentences up to MAX_SPEAK_CHARS each
def soft_limit() -> float                      # MAX_CALL_SECONDS - SPEAK_WAIT_SECONDS: when core starts to close
async def place(s: Settings, conn: sqlite3.Connection, a: Assistant, *, approvals: list[int], urgent: bool,  # and why (3.3)
                hold: Callable[[str], None], spawn: Spawn = spawn) -> Outcome
    # holds ringer.lock for the whole call; audits section 9; falls back per section 10;
    # raises ringer.RingFailed only when the owner's phone never rang (section 10)
    # `approvals` are the ids the "call placed" row carries (section 9); `hold` keeps text for the laptop
async def answer(s: Settings, conn: sqlite3.Connection, a: Assistant, *, hold: Callable[[str], None],
                 picked: Callable[[], None], spawn: Spawn = spawn_waiting) -> Outcome
    # section 3.1; holds ringer.lock from the first moment of waiting; `picked` is called when the owner calls
# inside: _End (control flow: reason, how, lines to say first); _Call, one call, with
#   _open()       reads out the first approval of this ring still waiting, or says "sorted"
#   _heard(text)  one utterance: phantom, stop word, echo, goodbye, or a turn task (section 6.2)
#   _turn(text)   calls Assistant.hear(text, verified=False, trace=trace, call=True); returns (answer, what to hold, question to read again)
#   _speak(answer, keep, question)   pieces() into speak commands, listen on the last one
#   _talk(spawn_child)  start to the end of the dialogue; _close(end); _reap(); _keep_rest()
```

### 12.2 Build order (stages; modules inside a stage are independent)
- **Stage 0 (one person, small, first).** `callproto.py`, `calltext.py`, the ringer changes of 7.1,
  `config.py` (7.5), `Assistant.offer_waiting` (7.4) and the `studio.ensure_models` parameter (7.6), each with its
  own tests. Everything else depends only on these signatures.
- **Stage 1 (in parallel, four people).**
  - A: `callctl.py` and the `server.py` change (7.2), with a fake `Child` that runs `callproc.run` in-process.
  - B: `callaudio.py` and `callmodels.py` (with tests that use fake Mouth, Ears and file sets).
  - C: `callproc.py` with a `FakePhone` in `tests/fakephone.py`, and the real `open_phone` / `TelegramPhone` (the only code that
    imports `telethon` and `pytgcalls`), written from `spec/SPEC-calls-api-notes.md`.
  - D: `pyproject.toml`, `uv.lock`, `ops/ahmad-release.ps1`, `ops/ahmad-setup.ps1` (the `calls` step),
    `ahmad.env.example`, the README paragraph and `tests/test_voice_imports.py`.
- **Stage 2 (one person).** End to end with a fake phone: core, a real child process, no network. Full test
  suite, ruff, the import guard. Merge to the integration branch.
- **Stage 3 (the owner, live).** In this order, one at a time: `ahmad-setup.ps1 calls`; release; one real call;
  hang up from the phone; decline; the owner does not answer; Do Not Disturb; then the 20-call count the earlier
  spec asks for; then measure memory and the time from answer to first word. Fix what the API notes list as
  unverified, then update that file.

## 13. Tests to write
The names below are the tests that exist (checked by script on 2026-12-22 against the files named). Tests use fakes
everywhere: no network, no Telegram, no sound device, no real model. Grouped by file; only call-related names are
listed for the older files.
- `tests/test_callproto.py`: `test_roundtrip_every_event`, `test_every_event_name_and_every_child_reason_is_covered_by_the_roundtrip`, `test_encode_is_compact_utf8_with_one_lf`, `test_encode_refuses_a_line_over_the_limit`, `test_encode_refuses_nan_and_infinity`, `test_the_longest_transcript_of_four_byte_characters_still_fits`, `test_decode_cuts_a_long_transcript_instead_of_refusing_it`, `test_decode_refuses_unknown_event_and_unknown_reason`, `test_decode_refuses_a_line_that_is_not_one_valid_message`, `test_decode_refuses_text_that_is_not_bytes`, `test_decode_ignores_unknown_fields`, `test_a_protocol_error_never_holds_the_line_or_its_cause`, `test_protocol_error_is_a_value_error`, `test_roundtrip_commands`, `test_a_missing_listen_becomes_false`, `test_an_unknown_say_key_is_not_for_the_decoder_to_refuse`, `test_speak_takes_text_up_to_the_limit`, `test_the_longest_speech_of_four_byte_characters_fits_one_line`, `test_the_speech_key_is_not_a_fixed_line`, `test_decode_command_refuses_a_malformed_command`, `test_hard_limit_shorter_than_alert_interval`, `test_ring_seconds_match_ringer`, `test_max_call_is_within_hard_limit_with_ring_and_ready`, `test_the_numbers_of_section_5`, `test_the_reason_sets_are_the_ones_of_section_4_and_10`, `test_a_reason_that_has_rung_the_phone_never_falls_back`, `test_the_module_imports_only_the_standard_library`
- `tests/test_calltext.py`: `test_the_table_has_exactly_the_lines_of_the_contract`, `test_on_it_matches_the_assistant`, `test_the_new_lines_say_what_the_spec_says`, `test_templates_do_not_match_any_intent`, `test_the_echo_check_does_catch_a_line_that_would_match`, `test_every_key_is_plain_text_without_digits_or_names`, `test_unknown_key_raises`, `test_opening_key_follows_urgent`, `test_the_module_imports_only_the_standard_library`
- `tests/test_callaudio.py`: `test_render_is_s16le_mono_24k`, `test_render_says_only_the_fixed_line_for_the_key`, `test_render_is_cached_by_key`, `test_speak_says_the_text_and_never_caches_it`, `test_the_synthesis_library_cannot_log_the_phonemes`, `test_a_voice_that_makes_no_audio_is_an_error_not_a_silent_line`, `test_the_models_load_from_core_own_copy_by_path_not_by_name`, `test_listen_returns_none_on_silence`, `test_listen_returns_text`, `test_listen_returns_an_empty_string_for_a_phantom`, `test_listen_drops_audio_while_speaking`, `test_listen_joins_a_sample_split_across_two_frames`, `test_listen_ends_when_the_frames_stop_and_when_the_time_is_up`, `test_listen_cuts_a_long_transcript_to_fit_one_protocol_line`, `test_listen_can_be_cancelled_and_closes_the_stream`, `test_the_transcript_is_only_returned_never_logged_printed_or_written`, `test_an_ears_failure_does_not_put_the_transcript_in_the_error`, `test_importing_the_audio_modules_costs_nothing`
- `tests/test_callmodels.py`: `test_prepare_copies_and_verifies`, `test_prepare_rejects_a_wrong_hash_and_leaves_no_file`, `test_prepare_refuses_a_missing_file_and_names_it`, `test_prepare_replaces_a_tampered_copy_only_from_a_good_source`, `test_prepare_leaves_no_part_file`, `test_an_os_error_becomes_a_fixed_failure_without_its_text`, `test_ready_false_when_any_file_missing`, `test_whisper_table_has_the_four_files_with_64_hex_hashes`, `test_whisper_table_is_the_one_in_the_spec`
- `tests/test_callproc.py` (fake phone, fake voice, in-process queues): `test_full_dialogue_emits_events_in_order`, `test_every_line_of_the_table_can_be_said`, `test_child_refuses_unknown_say_text`, `test_unknown_commands_are_refused_without_effect`, `test_hangup_command_waits_for_the_goodbye_before_ending`, `test_silence_ends_the_call`, `test_an_empty_transcript_is_heard_not_silence`, `test_there_is_no_limit_on_the_number_of_exchanges`, `test_speak_plays_the_parts_in_order_with_one_spoke_and_then_listens`, `test_speak_without_listen_does_not_listen`, `test_owner_hangup_during_a_long_text_ends_at_once`, `test_a_hangup_does_not_wait_for_a_render`, `test_free_text_never_leaves_the_child`, `test_the_longest_transcript_still_fits_one_protocol_line`, `test_a_long_transcript_is_cut`, `test_audio_is_paced_in_real_time_in_10ms_chunks`, `test_nothing_is_waiting_when_the_listening_begins`, `test_echo_never_reaches_the_listener`, `test_decline_busy_and_no_answer_map_to_codes`, `test_a_hangup_update_during_the_ring_does_not_override_the_dial_outcome`, `test_media_failure_maps_to_media_failed`, `test_a_dial_that_never_ends_is_media_failed`, `test_owner_hangup_ends_with_owner_hung_up`, `test_owner_hangup_while_speaking_stops_the_speech`, `test_stdin_end_means_hangup`, `test_stdin_end_means_hangup_during_the_ring`, `test_stdin_end_before_ringing_ends_without_ringing`, `test_a_hangup_command_before_ringing_stops_the_ring`, `test_max_call_time_hangs_up`, `test_max_call_time_counts_from_connected_not_from_the_start`, `test_hard_limit_ends_the_child`, `test_hard_limit_before_ringing_is_an_internal_error`, `test_not_signed_in_is_reported_before_ringing`, `test_before_ringing_only_the_allowed_codes_are_sent`, `test_after_ringing_every_child_code_goes_through`, `test_a_code_that_is_not_a_reason_becomes_internal_error`, `test_the_voice_is_loaded_from_the_models_folder_and_the_openings_rendered_before_ready`, `test_models_that_cannot_load_end_before_ringing`, `test_the_missing_calls_extra_is_an_internal_error`, `test_a_voice_that_cannot_render_the_openings_is_audio_failed`, `test_error_text_never_leaves_the_child`, `test_the_transcript_is_only_ever_in_heard_text`, `test_the_stdin_reader_cuts_long_lines_and_marks_the_end`, `test_stdout_is_protocol_only_even_after_a_stray_print_and_a_raw_fd_write`, `test_the_child_exits_by_itself_at_the_hard_limit`, `test_importing_the_child_pulls_in_no_heavy_module`, `test_notice_flag_set_before_start_and_owner_seeded_with_a_list`, `test_registers_only_two_handlers`, `test_loggers_are_critical`
- `tests/test_callctl.py` (a fake child that runs `callproc.run` in-process, an in-memory database, a fake assistant): `test_two_way_dialogue_end_to_end`, `test_a_calm_alert_opens_with_the_calm_line`, `test_an_approval_answered_already_is_not_read_out`, `test_audit_rows_are_placed_answered_ended`, `test_nothing_said_by_either_side_reaches_the_audit_or_the_log`, `test_a_failing_turn_audits_only_the_error_class_and_keeps_the_question`, `test_yes_approves_only_the_question_just_read_then_the_next`, `test_okay_in_conversation_approves_nothing`, `test_a_yes_lands_on_the_question_read_out_whatever_the_laptop_has_open`, `test_a_question_put_on_a_call_is_not_left_open_for_the_laptop`, `test_a_yes_does_nothing_once_the_question_was_answered_elsewhere`, `test_spoken_no_rejects_the_one_read_out`, `test_a_fixed_reply_leaves_the_question_open_and_never_reaches_hear`, `test_our_own_line_played_back_is_an_echo`, `test_a_piece_of_what_was_just_said_is_an_echo_only_if_long_or_a_reply`, `test_leave_it_refuses_although_the_question_says_those_words`, `test_okay_answers_the_second_question_although_the_answer_before_it_said_okay`, `test_bye_hangs_up`, `test_loosening_is_still_refused_on_a_call_in_call_words`, `test_there_is_no_cap_on_the_number_of_turns`, `test_pieces_are_whole_sentences_within_the_limit_and_nothing_unsayable`, `test_a_long_answer_goes_in_parts_and_only_the_last_listens`, `test_an_answer_with_nothing_to_say_is_didnt_catch`, `test_on_it_comes_first_and_a_slow_task_says_it_is_still_going`, `test_a_task_that_outlives_the_call_finishes_once_and_is_held_once`, `test_an_answer_cut_off_by_a_hang_up_is_held`, `test_at_the_time_limit_a_text_still_playing_is_cut_and_held`, `test_a_question_cut_off_is_not_held`, `test_max_call_time_says_goodbye_and_hangs_up`, `test_core_closes_before_the_child_would_cut_it_off`, `test_a_halt_during_a_task_cancels_it_and_holds_nothing`, `test_a_halt_raised_by_the_task_ends_the_call_and_the_task_still_finishes`, `test_halt_from_another_task_cancels_the_call_and_audits_halted`, `test_cancelled_call_still_audits_call_ended`, `test_halt_cancels_and_kills_the_child`, `test_a_second_halt_cannot_skip_the_cleanup`, `test_hard_limit_kills_and_records_hard_limit`, `test_a_hard_limit_before_ringing_is_not_reported_as_a_ring`, `test_protocol_error_hangs_up_then_kills`, `test_a_line_that_is_too_long_is_a_protocol_error`, `test_a_ring_seen_while_hanging_up_still_forbids_the_plain_ring`, `test_an_event_out_of_place_after_connected_is_a_protocol_error`, `test_the_owner_hanging_up_is_recorded`, `test_child_that_cannot_start_falls_back_to_plain_ring`, `test_a_child_that_is_never_ready_is_killed_and_falls_back`, `test_child_dead_before_ringing_falls_back_to_plain_ring_once`, `test_no_plain_ring_after_ringing`, `test_any_sign_of_a_ring_forbids_the_plain_ring`, `test_a_child_that_ends_itself_follows_the_rule`, `test_fallback_runs_only_for_the_listed_reasons_and_only_before_ringing`, `test_not_signed_in_raises_ring_failed_and_does_not_fall_back`, `test_declined_busy_no_answer_do_not_ring_again`, `test_the_plain_ring_failing_is_the_callers_to_audit`, `test_a_ringer_that_is_not_set_up_never_waits_or_starts_a_child`, `test_ringer_lock_is_held_for_the_whole_call_and_the_fallback`, `test_the_plain_ring_waits_until_the_child_has_exited`, `test_second_call_waits_for_the_first`, `test_enabled_needs_the_switch_and_a_configured_ringer`, `test_unavailable_reason_names_the_first_thing_that_is_missing`, `test_the_counted_reasons_are_real_codes_and_never_those_that_already_fall_back`, `test_two_failed_calls_in_a_row_stop_two_way_calling`, `test_the_three_reasons_count_together`, `test_one_failure_then_a_connected_call_keeps_two_way_calling`, `test_a_connected_call_resets_the_count`, `test_a_call_that_dies_after_connecting_is_not_a_failure`, `test_a_normal_hang_up_does_not_count`, `test_a_decline_a_busy_phone_and_no_answer_do_not_count`, `test_no_other_reason_counts_even_before_connected`, `test_a_call_that_is_halted_is_not_counted`, `test_two_way_calling_resumes_after_the_cool_down_and_the_next_call_is_a_probe`, `test_a_missing_part_is_named_before_recent_failures`, `test_the_modules_looked_for_are_the_calls_extra_and_none_is_imported`, `test_prepare_remembers_a_fixed_code_and_never_raises_or_repeats_the_error`, `test_child_env_has_no_secret_keys`, `test_child_finds_the_env_file_with_only_the_scrubbed_environment`, `test_spawn_starts_the_child_the_way_section_4_says`, `test_the_real_process_wrapper_reads_writes_waits_and_survives_a_dead_child`
- `tests/test_call_end_to_end.py` (a real child process): `test_a_two_way_exchange_across_the_process_boundary`, `test_a_calm_alert_opens_with_the_calm_line_in_the_real_child`, `test_a_spoken_no_rejects_only_the_one_read_out`, `test_a_stop_word_does_not_halt_and_bye_hangs_up`, `test_the_timer_thread_ends_a_wedged_child_after_ringing_and_the_lock_is_free`, `test_a_child_wedged_before_ringing_is_ended_by_the_timer_and_falls_back_once`, `test_what_the_owner_said_is_in_no_log_no_audit_row_and_no_output_of_the_child`, `test_the_client_is_disconnected_before_ended_on_every_path_except_a_hard_kill`
- `tests/test_callphone.py` (the telephony code with stubs): `test_dial_errors_map_to_fixed_codes`, `test_dial_plays_24khz_mono_with_a_ring_timeout_and_then_records_16khz`, `test_a_failed_record_is_media_failed`, `test_send_goes_to_the_microphone_of_the_owner_call`, `test_a_failed_send_is_media_failed`, `test_hang_up_and_close_never_raise`, `test_close_disconnects_the_client`, `test_incoming_frames_of_the_owner_are_queued_and_other_chats_are_ignored`, `test_the_backlog_drops_the_oldest_frame`, `test_a_discard_by_the_owner_chat_sets_hung_up`, `test_a_discard_without_a_chat_attribute_counts`, `test_open_phone_without_ringer_settings_is_not_configured`, `test_open_phone_not_signed_in_disconnects_and_never_starts_pytgcalls`, `test_a_missing_calls_extra_is_an_internal_error`, `test_a_connect_failure_is_an_internal_error_without_the_text`, `test_a_start_failure_disconnects_the_client`, `test_open_phone_never_calls_client_start`, `test_nothing_is_logged_at_info_by_the_libraries_loggers`
- `tests/test_assistant.py` (call and offer rules): `test_a_cafe_locally_is_an_ordinary_question`, `test_offer_waiting_opens_the_oldest_approval`, `test_a_turn_after_offer_waiting_can_reject_but_never_approve_when_not_verified`, `test_whats_waiting_asks_through_offer_waiting_and_says_the_same_as_before`, `test_a_call_loosens_nothing`, `test_a_call_works_the_laptop_with_text_control_off`, `test_a_call_says_on_it_before_claude_answers`
- `tests/test_approvals.py` (a call's yes and no, and the call question wording): `test_a_call_yes_runs_only_the_open_approval_and_only_once`, `test_a_call_yes_with_no_open_question_approves_nothing`, `test_a_call_yes_to_a_stale_approval_runs_nothing`, `test_a_call_yes_to_an_offer_is_refused_and_saves_no_rule`, `test_a_call_approval_never_offers_to_stop_asking`, `test_every_way_of_asking_on_a_call`, `test_off_a_call_the_question_is_worded_as_before_and_nothing_is_traced`, `test_no_sentence_of_a_call_question_reads_as_a_reply`
- `tests/test_ring_alerts.py` (ring, call, failure counts): `test_a_halt_during_the_text_push_means_no_ring`, `test_two_approvals_due_a_moment_apart_give_one_call`, `test_a_failed_call_is_audited_and_the_text_is_still_counted`, `test_an_unexpected_error_in_the_call_does_not_escape_and_leaks_nothing`, `test_a_call_that_hangs_is_given_up_so_the_alert_loop_goes_on`, `test_a_halt_during_the_call_hangs_up_quietly_with_the_ring_already_counted`, `test_a_shutdown_during_the_call_is_not_swallowed`, `test_ring_owner_uses_callctl_when_usable`, `test_a_call_is_urgent_when_any_approval_due_is`, `test_ring_owner_uses_the_plain_ring_when_off`, `test_unavailable_extra_falls_back_to_plain_ring_and_audits_the_reason`, `test_two_failed_calls_in_a_row_make_the_next_ring_the_plain_one`, `test_a_call_that_never_rang_is_audited_as_a_failed_ring`, `test_caps_and_checks_are_unchanged_for_calls`, `test_call_wait_is_not_the_90s_ring_timeout`, `test_a_call_is_given_up_after_the_hard_limit_plus_the_grace`, `test_a_halt_during_a_call_cancels_it_with_the_ring_already_counted`
- `tests/test_ringer.py` (ring lock and client, settings): `test_client_listen_flag_sets_receive_updates`, `test_client_builds_a_real_telethon_client_with_updates_on_or_off`, `test_ring_locked_runs_under_the_callers_lock`, `test_ring_locked_keeps_the_ring_behaviour`, `test_a_ring_that_cannot_work_does_not_wait_for_the_lock`, `test_owner_returns_id_and_access`, `test_owner_refuses_when_the_ringer_is_not_set_up`, `test_ahmad_calls_is_on_only_when_clearly_on`, `test_ahmad_calls_blank_or_unclear_is_off_and_never_stops_core`, `test_ahmad_calls_defaults_to_off_and_reads_from_the_env_file`, `test_the_example_file_shows_ahmad_calls_commented_out`
- `tests/test_voice_imports.py` (core imports no heavy module): `test_core_never_imports_voice_deps`, `test_call_modules_import_no_heavy_dependency`, `test_callctl_has_no_telethon_or_phone_import_of_its_own`
- `tests/test_setup_scripts.py` (calls step and release): `test_release_syncs_the_calls_extra`, `test_release_makes_the_calls_folders`, `test_setup_calls_hashes_match_python`, `test_the_calls_step_copies_both_sets_and_can_run_again`, `test_the_calls_step_never_downloads_and_makes_nothing_without_the_cache`, `test_the_calls_step_needs_the_work_folder_from_the_user_step`

## 14. Boundaries (what this change must not touch)
- The text alert, its schedule, the 3-ring cap, the 10-minute spacing, the calendar check and the halt rules.
- The approval gate and the verified-yes rule for texts and offers. A call may approve only the approval just asked
  (section 6.3, owner decision of 2026-12-21).
- The voice daemon, the window, the video factory.
- The `ahmad.env` format: only `AHMAD_CALLS` is new.

## 15. Open and unverified items
Owner decisions of 2026-12-21 (items 1, 2, 4, 5, 6 and 8) and open items (3, 7, 9 and 10).
1. Decided 2026-12-21: a spoken yes approves only the approval Ahmad has just asked, while it is still waiting. A
   texted yes is still refused (section 6.3).
2. Decided 2026-12-21: a call controls the laptop whether or not `computer.by_text` is on (section 7.4).
3. Default, not answered by the owner: misheard words act at once. A misheard "yes" would approve the approval just
   asked, and Whisper sometimes writes "No." for noise, which rejects the approval just asked; the owner can ask again at the laptop. Mitigations in the design:
   the existing phantom list and log-probability filter, the voice detector's minimum speech length, and the
   half-duplex rule so Ahmad's own voice is not heard.
4. Decided 2026-12-21: answers are spoken, model text included. Decided 2026-12-23: private answers too
   (section 6.2).
5. Decided 2026-12-21: the owner accepts the extra Telegram risk of real calls, and the caps stay. Unverified: the ban
   risk for real calls may be larger than for ringing.
6. Decided 2026-12-21: the owner approved downloading the libraries. Licence: `py-tgcalls` and `ntgcalls` are LGPL 3.0
   or later.
7. **A call that fails after `ringing` does not fall back to the plain ring, but repeated failures pause calling.**
   Not falling back keeps the ring caps honest (one ring per slot). On its own it would mean that a systematic
   two-way failure, such as Telegram rejecting pytgcalls' protocol description, silently stops all rings while
   the text alerts still go out. Built mitigation (section 10, "Systematic failures"): after two calls that end
   before `connected` with `ring_failed`, `media_failed` or `child_died`, with no connected call between them,
   every ring for the next 6 hours is the plain ring, and `ring_owner` audits `call unavailable` with the reason
   `recent_failures`. A call that connects resets the count. After the 6 hours one call is tried again as a
   probe: if it fails the plain ring is used for another 6 hours. The count is kept in core's memory and is
   forgotten at a restart. Still to confirm with the owner: the limit of 2 and the 6 hours are guesses, to be
   tuned after the live calls of stage 3; and a halt that cancels a call after it connected does not reset the
   count (a halt skips the bookkeeping, which is rare and errs towards the plain ring).
8. Decided 2026-12-21: no stop word halts Ahmad on a call. A stop word gets `no_stop`, and the call goes on
   (section 6.2). The earlier question (hang up at once, or halt and say "stopped") is withdrawn.
9. **Do not run the ringer's terminal commands during a call.** `python -m ahmad.core.ringer ring` and `login`
   open the ringer session from a separate process that cannot see core's lock. Two connections with one
   session make Telegram invalidate it, and the owner would have to log in again. This already holds today
   between a terminal ring and a core ring.
10. **Known limit: results live in memory only.** A turn's answer exists only in core's memory until it is spoken or
    held. If core exits before that, the answer is lost. Nothing is written to disk to prevent it, because the
    transcript and the answer must never be written (section 8). Accepted for now; the owner decides whether it
    needs a change.

Unverified, needs a real call (the full list is in `spec/SPEC-calls-api-notes.md`, section 5): whether the
owner's app accepts a call from pytgcalls' protocol; whether ntgcalls honours 24 kHz and 16 kHz external audio;
the frame size and pacing `send_frame` needs; which device incoming frames report; hang-up and lost-connection
behaviour; ring to media time; echo on the owner's phone; whether the native library loads under the `ahmad`
account with no sound device and keeps loading under Windows Smart App Control; the child's peak memory with
all models loaded; whether `ahmad.voice.audio` (which imports `winmm` through ctypes) imports cleanly in the
child with no sound device (if not, copy `to_pcm` and `from_pcm`, which are four lines). Only the failures
that happen before `ringing` degrade to the plain ring (section 10): a child that cannot import the native
library is `internal_error` or `child_died_early`, which fall back. A problem that only shows once the phone
rings (media, rates, echo) ends the call without a second ring.
