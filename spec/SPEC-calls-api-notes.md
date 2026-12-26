# Two-way calls: verified API notes (py-tgcalls 3.0.1, ntgcalls 3.0.7)

Status: written 2026-12-21 for `spec/SPEC-calls.md`. Everything marked VERIFIED was read from the installed
source of the two packages (and Telethon 1.46.0) in a throwaway virtual environment, or was checked by a small
offline script that never opened a network connection and never touched Telegram. Everything marked UNVERIFIED
needs a real call to the owner's phone and must not be relied on until the first live test (see the last
section). Nothing here has been run against Telegram.

Versions read: py-tgcalls 3.0.1 (pure Python; needs `aiohttp`, `ntgcalls>=3.0.2,<4`, `deprecation`),
ntgcalls 3.0.7 (native `ntgcalls.cp312-win_amd64.pyd`), Telethon 1.46.0 (already a base dependency of Ahmad).
New transitive packages the `calls` extra pulls in besides the two: `aiohttp`, `aiosignal`, `frozenlist`,
`multidict`, `yarl`, `propcache`, `attrs`, `aiohappyeyeballs`, `deprecation`, `packaging`. The native module
imported fine on 2026-12-21 with Windows Smart App Control in evaluation mode; it may be blocked later (see
"Unverified").

## 1. Verified imports

```python
from pytgcalls import PyTgCalls, filters  # filters is a submodule of pytgcalls
from pytgcalls.types import (
    CallConfig,
    MediaStream,
    RecordStream,
    ExternalMedia,
    StreamFrames,
    Frame,
    Device,
    Direction,
    ChatUpdate,
)
from pytgcalls.types.raw import AudioParameters  # NOT in pytgcalls.types
from pytgcalls.exceptions import CallBusy, CallDeclined, TimedOutAnswer, NotInCallError
from pytgcalls.pytgcalls_session import PyTgCallsSession
from ntgcalls import TelegramServerError, ConnectionNotFound  # raised/used by the connect path
```

`from pytgcalls import AudioParameters` and `from pytgcalls.types import AudioParameters` do not work: the class
lives in `pytgcalls.types.raw`. `CallDiscarded` also exists in `pytgcalls.exceptions` but is not used for
private calls (see 2.8).

## 2. Verified behaviour

### 2.1 Signatures

- `PyTgCalls(app, workers=12)`. The constructor reads `asyncio.get_event_loop()`, so build it inside the
  running loop. Its methods are wrapped by a runtime type checker (`@statictypes`): passing the wrong type
  raises at call time.
- `await calls.start()`; `await calls.play(chat_id, stream=None, config=None)`;
  `await calls.record(chat_id, stream=None, config=None)`;
  `await calls.send_frame(chat_id, device, data: bytes, frame_data=Frame.Info())`;
  `await calls.leave_call(chat_id, close=False)`; `@calls.on_update(filters=None)` decorator.
- `chat_id` greater than 0 means a private (peer to peer) call to that user id. A call update handler is
  invoked as `async def handler(client: PyTgCalls, update)`.
- `CallConfig(timeout=60, conference=False)`: `timeout` is how many seconds `play()` waits for the owner to
  answer.
- `MediaStream(media_path, audio_parameters=AudioQuality.HIGH, video_parameters=..., audio_path=None,
  audio_flags=Flags.AUTO_DETECT, video_flags=Flags.AUTO_DETECT, headers=None, ffmpeg_parameters=None,
  ytdlp_parameters=None)`; `media_path` may be `ExternalMedia.AUDIO` (a flag; `VIDEO` also exists).
- `RecordStream(audio=False, audio_parameters=AudioQuality.HIGH, camera=False, screen=False)`; `audio=True`
  means an external audio source (frames are delivered to Python).
- `AudioParameters(bitrate=48000, channels=1)` is capped at 96000 and 2. The field called `bitrate` is passed
  to ntgcalls as `AudioDescription(sample_rate=...)`, so it is a sample rate in hertz.
  `AudioQuality` values (rate, channels): STUDIO (96000, 2), HIGH (48000, 2), MEDIUM (36000, 1),
  LOW (24000, 1).
- `Device` flags: `MICROPHONE`, `SPEAKER`, `CAMERA`, `SCREEN`. `Direction` flags: `OUTGOING`, `INCOMING`.
- `StreamFrames(chat_id, direction, device, frames: list[Frame])`; each `Frame` has `ssrc`, `frame` (bytes)
  and `info`.
- Filters: `filters.stream_frame(directions=None, devices=None)`, `filters.chat_update(ChatUpdate.Status.X)`,
  `filters.chat(chats)`, `filters.stream_end(...)`. Filters combine with `&`, `|` and `~`.
- `ChatUpdate.Status` members: `KICKED`, `LEFT_GROUP`, `CLOSED_VOICE_CHAT`, `INVITED_VOICE_CHAT`,
  `DISCARDED_CALL`, `INCOMING_CALL`, `BUSY_CALL`, `MIGRATE_TO_CONFERENCE_CALL`, `INCOMING_CONFERENCE_CALL`.

### 2.2 `start()` does three things the child must handle

1. It prints a licence banner to standard output and then fetches two small version files from
   `raw.githubusercontent.com` (an outbound request nobody asked for; its errors are swallowed). Both happen
   only while the class attribute `PyTgCallsSession.notice_displayed` is `False`. Setting it to `True` before
   `calls.start()` skips the banner and the fetch.
2. If the Telethon client is not connected yet it calls Telethon's own `start()`, which asks for a phone number
   and code on standard input when the session is not authorised. In the child, standard input is the
   protocol pipe, so the child must connect the client itself and check `await client.is_user_authorized()`
   before pytgcalls starts. Because the client is already connected, pytgcalls reuses it and opens no second
   connection.
3. If the Telethon client was built with `receive_updates=False` (as `ringer._client` does today) pytgcalls
   logs a warning and does NOT register for call updates. Telethon sets `_no_updates = True` for that setting
   (checked offline). Without updates the "answered", "declined" and "hung up" notifications never arrive, so
   `play()` can only end with `TimedOutAnswer`. The child must use `receive_updates=True`.

### 2.3 The owner's peer must be seeded into the session cache

pytgcalls resolves the user with `client.get_input_entity(owner_user_id)` (integer id). A string session
starts with no cached entities, so Telethon falls back to `GetUsersRequest` with access hash 0, which only
works for contacts. Seed the cache before `play()`, from the settings the ringer already has
(`notify.chat_of(s)` and `s.telegram_ringer_owner_access`):

```python
client.session.process_entities([types.User(id=owner_id, access_hash=owner_access)])
```

Checked offline: with a list this stores the entity and `await client.get_input_entity(owner_id)` returns
`InputPeerUser(user_id=owner_id, access_hash=owner_access)`. With a single `User` object instead of a list
nothing is stored (Telethon only unpacks `.user`, `.users`, `.chat`, `.chats` of a single object).

### 2.4 `play()` returns only when media is connected

For a private call `play()` does, in order: fetch the Diffie-Hellman config (`GetDhConfigRequest`, same as the
ringer does today), create the native call, request the call with `RequestCallRequest`, wait up to
`config.timeout` seconds for the owner to answer, exchange keys, confirm, connect, then wait for the native
connection state to become CONNECTED. It returns only after that. Failure outcomes, all verified in source:

| What happened | What `play()` raises |
| --- | --- |
| The owner declines (Telegram sends `PhoneCallDiscarded`, not busy) | `CallDeclined` |
| The owner is busy (arrives as `PhoneCallDiscarded` with the busy reason) | `CallBusy` |
| Nobody answers within `config.timeout` | `TimedOutAnswer` (pytgcalls first discards the call as missed itself) |
| Media does not reach CONNECTED (failed, timeout or closed) | `ntgcalls.TelegramServerError` |
| `start()` not called, or client not connected, or no client | `ClientNotStarted`, `MTProtoClientNotConnected`, `NoMTProtoClientSet` |

A busy discard also carries the plain discarded flag, so a handler that tests flags must test
`BUSY_CALL` first. `CallDiscarded` is only raised when the chat is NOT in the private-call table, so it does
not occur for private calls. The `RING_SECONDS` ring (30 s today) maps to `CallConfig(timeout=30)`. The
exception names above are the only ones the child needs to map; everything else becomes the fixed code
`ring_failed`.

### 2.5 Audio goes in and out as raw frames, with no ffmpeg

`MediaStream(ExternalMedia.AUDIO, ...)` has no path, so its `check_stream()` takes neither the ffprobe branch
nor the ffmpeg branch (read in `types/stream/media_stream.py`: the video part falls to `self.camera = None`
when there is no path and the audio part is skipped when the audio source is external). Core's account has no
ffmpeg or ffprobe and does not need any. Pass `video_flags=MediaStream.Flags.IGNORE` anyway so no video
stream is ever set up.

- Outgoing audio: `play(owner_id, MediaStream(ExternalMedia.AUDIO, AudioParameters(24000, 1),
  video_flags=MediaStream.Flags.IGNORE), CallConfig(timeout=30))`, then
  `send_frame(owner_id, Device.MICROPHONE, pcm_bytes)` for each chunk. 24000 hertz mono is exactly what
  Kokoro produces, so no resampling is needed (if ntgcalls honours the rate: see "Unverified").
- Incoming audio: after `play()` has returned, `record(owner_id, RecordStream(audio=True,
  audio_parameters=AudioParameters(16000, 1)))`. `record()` installs an external source in the
  microphone slot of a PLAYBACK media description, and incoming audio then arrives as `StreamFrames` updates
  with `direction == Direction.INCOMING`. 16000 hertz mono is what Whisper and the Silero voice detector use.
  Filter with `filters.stream_frame(Direction.INCOMING)` and do NOT filter by device, because which `Device`
  value incoming frames carry was not verified.
- The raw format is signed 16 bit little endian PCM: the ffmpeg command lines pytgcalls builds for the same
  streams use `-f s16le -ac <channels> -ar <rate>` (`ffmpeg.py` and `types/stream/record_stream.py`). This is
  strong evidence, not proof, for external frames.
- Every callback registered with `on_update` is awaited together inside the update dispatcher
  (`asyncio.gather`), so a handler must only put the frame bytes on an `asyncio.Queue` and return.

### 2.6 Ending a call

- Owner hangs up after connect: the Telethon bridge turns `PhoneCallDiscarded` into
  `ChatUpdate(owner_id, Status.DISCARDED_CALL)` (with `BUSY_CALL` added for the busy reason), pytgcalls stops
  the native call and clears its tables, then passes the update to handlers. Register
  `filters.chat_update(ChatUpdate.Status.DISCARDED_CALL)`. This was read in source, not run.
- Ahmad hangs up: `await calls.leave_call(owner_id)`. For a private call it stops the native call and sends
  `DiscardCallRequest` with the hang-up reason. It raises `NotInCallError` if there is no call.
- Connection lost after connect: pytgcalls discards the call itself and clears its tables, and no `ChatUpdate`
  was found for that path in the source. The child therefore needs its own watchdogs (no incoming frames for
  a while, silence limit, maximum call length), which the spec requires anyway.

### 2.7 Other things found in the source

- `calls.mtproto_client` returns the Telethon bridge. `calls.cache_user_peer` is only used for group calls and
  is not needed.
- pytgcalls logs every update at DEBUG level on the logger `pytgcalls` (`Received: %s`). The child sets the
  loggers `pytgcalls` and `telethon` to CRITICAL, as the ringer does for Telethon, because request logs
  contain the owner's access hash.
- pytgcalls decides the DC for a call from Telegram errors by itself (`BridgedClient.extract_dc`); this path
  is UNVERIFIED in practice.
- Native code may write to file descriptor 1. A Python-level redirect of `sys.stdout` does not catch that, so
  the child saves the real standard output with `os.dup(1)`, then `os.dup2(2, 1)`, and writes the protocol to
  the saved copy (see the skeleton).

## 3. Differences from the earlier research notes

1. `AudioParameters` is in `pytgcalls.types.raw`, not `pytgcalls.types`.
2. The Telethon client must be built with `receive_updates=True`. Today's ringer builds it with
   `receive_updates=False`, which also means the module text "the ringer never listens" stops being true for
   the child.
3. `start()` prints to standard output and makes outbound HTTPS requests unless
   `PyTgCallsSession.notice_displayed` is set first.
4. `start()` can prompt on standard input through Telethon; the child must connect and check authorisation
   itself.
5. The owner must be seeded into the session entity cache (list form), or `play()` fails for a non-contact.
6. `play()` blocks until media is connected and raises named exceptions; there is no separate "answered"
   callback to wait for.
7. Incoming audio needs a separate `record()` call after `play()`.
8. Decline, busy and no answer are three different exceptions (`CallDeclined`, `CallBusy`, `TimedOutAnswer`),
   not one generic failure.

## 4. Skeleton of the child's main loop (pseudo-code with the real names)

Note (added after the build): this sketch predates the `speak` command and the split into `callctl` and `callproc`. It
shows only `say`. The built child is `ahmad/core/callproc.py`, and it is the protocol. The verified facts above are unchanged.

```python
async def main():
    keep = os.dup(1)
    os.dup2(2, 1)  # protocol goes to `keep`, stray prints go to stderr
    out = os.fdopen(keep, "wb")
    for name in ("pytgcalls", "telethon"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    s = Settings()
    # the models load while the phone is set up, and `ready` waits for both: core's ready timeout covers this
    models = asyncio.create_task(asyncio.to_thread(load_voice, s))  # callaudio.Voice(models_dir, voice)
    client = ringer.client(s, listen=True)  # TelegramClient(..., receive_updates=True, ...)
    await client.connect()  # never client.start(): it prompts on stdin, which is the protocol pipe
    if not await client.is_user_authorized():
        return emit(out, {"event": "ended", "reason": "not_signed_in", "seconds": 0})
    client.session.process_entities([types.User(id=owner_id, access_hash=owner_access)])  # a list
    PyTgCallsSession.notice_displayed = True
    calls = PyTgCalls(client)
    heard: asyncio.Queue[bytes] = asyncio.Queue()
    hung_up = asyncio.Event()

    @calls.on_update(filters.stream_frame(Direction.INCOMING))
    async def _frames(_, update: StreamFrames):
        if update.chat_id == owner_id:
            for f in update.frames:
                heard.put_nowait(f.frame)  # enqueue only; never work in a handler

    @calls.on_update(filters.chat_update(ChatUpdate.Status.DISCARDED_CALL))
    async def _hangup(_, update: ChatUpdate):
        hung_up.set()

    await calls.start()
    voice = await models
    emit(out, {"event": "ready", "v": PROTOCOL_VERSION})  # models are loaded: core may now send commands
    emit(out, {"event": "ringing"})  # BEFORE play(): play() blocks until the owner has answered
    try:
        await calls.play(
            owner_id,
            MediaStream(ExternalMedia.AUDIO, AudioParameters(24000, 1), video_flags=MediaStream.Flags.IGNORE),
            CallConfig(timeout=RING_SECONDS),
        )
    except CallBusy:  # before CallDeclined: a busy discard also carries the plain discarded flag
        return emit(out, {"event": "ended", "reason": "busy", "seconds": 0})
    except CallDeclined:
        return emit(out, {"event": "ended", "reason": "declined", "seconds": 0})
    except TimedOutAnswer:
        return emit(out, {"event": "ended", "reason": "no_answer", "seconds": 0})
    except ntgcalls.TelegramServerError:  # the media connection failed after the owner answered
        return emit(out, {"event": "ended", "reason": "media_failed", "seconds": 0})
    except Exception:
        return emit(out, {"event": "ended", "reason": "ring_failed", "seconds": 0})  # never str(e)
    connected = monotonic()
    deadline = connected + MAX_CALL_SECONDS  # counted from `connected`, not from the start of the process
    emit(out, {"event": "connected"})
    await calls.record(owner_id, RecordStream(audio=True, audio_parameters=AudioParameters(16000, 1)))
    try:
        async for command in read_commands(sys.stdin):  # {"say": key, "listen": bool} | {"hangup": true}
            if command is hangup or hung_up.is_set() or monotonic() > deadline:
                break
            if "say" in command and command["say"] in calltext.LINES:  # anything else: {"event": "refused"}
                pcm = await asyncio.to_thread(voice.render, command["say"])  # 24 kHz s16le mono
                for chunk in chunks(pcm):  # 10 ms, paced in real time
                    await calls.send_frame(owner_id, Device.MICROPHONE, chunk)
                    await pace()
                emit(out, {"event": "spoke", "key": command["say"]})
                if command["listen"]:
                    text = await voice.listen(
                        heard, start_timeout=SILENCE_SECONDS, max_seconds=LISTEN_MAX_SECONDS
                    )
                    # the text goes only into `heard`, which core keeps in memory; "silence" when it is None
                    emit(
                        out,
                        {"event": "heard", "text": text, "seconds": taken}
                        if text is not None
                        else {"event": "silence"},
                    )
    finally:
        with contextlib.suppress(Exception):
            await calls.leave_call(owner_id)
        await client.disconnect()
        # always last
        emit(out, {"event": "ended", "reason": reason, "seconds": int(monotonic() - connected)})
```

## 5. UNVERIFIED: needs a real call (do not rely on any of this)

1. Whether the owner's Telegram app accepts a call placed through pytgcalls' own protocol description instead
   of the hand written `PhoneCallProtocol` the ringer sends today (layers 65 to 92, library version "3.0.0").
2. Whether ntgcalls honours `AudioParameters(24000, 1)` for outgoing and `AudioParameters(16000, 1)` for
   incoming external audio. Fallback if not: send and receive at 48000 hertz and resample with numpy in
   `callaudio`.
3. The exact byte layout (signed 16 bit little endian, interleaved), the size of the chunks `send_frame`
   expects (10 ms is the planned size), whether it needs whole chunks, and whether it paces or buffers by
   itself or must be fed in real time (the plan feeds on a wall-clock schedule with a small head start).
4. How many bytes each incoming `Frame` carries and at what rate the `StreamFrames` updates arrive.
5. Whether `record()` can be called right after `play()` on a private call, and which `Device` the incoming
   frames report.
6. That a hang-up after connect really produces `ChatUpdate.Status.DISCARDED_CALL` in handlers, and how long
   the connection-lost path takes to end the call.
7. How long ringing, answering and media connecting take, and whether media connects at all from the laptop's
   network (peer to peer needs UDP; Telegram relays are the fallback).
8. Whether the native library loads and runs under the `ahmad` standard user on a machine with no sound
   device, and whether Windows Smart App Control, Defender or SmartScreen blocks `ntgcalls...pyd` on the real
   machine later (it did not on 2026-12-21).
9. Whether the owner's phone applies echo cancellation. The design is half duplex (Ahmad does not listen
   while it speaks, nor for a short time after) either way.
10. Peak memory of the child with Whisper `small.en` (int8), Kokoro (int8) and onnxruntime loaded together,
    and how long the models take to load. Must be measured.
11. Which data centre handling the call needs and whether the `BadRequestError` data centre switch path works.
12. That the Whisper `small.en` model and the Silero voice detector `silero_vad_v6.onnx` shipped inside the
    pinned faster-whisper wheel behave the same way inside the child as in the voice daemon (they are the
    same files, only the process differs).

## Incoming calls (read in the source and run offline against py-tgcalls 3.0.1, 2026-12-23)
The network requests were replaced for this run; the library's own code was the real one.

- When someone calls, pytgcalls keeps the request in `_p2p_configs[caller_id]` and sends
  `ChatUpdate.Status.INCOMING_CALL` with `chat_id` = the caller's user id. It picks up nothing by itself.
- `play(caller_id, ...)` then accepts that call (`accept_call`) instead of placing one.
- If the caller has hung up before `play()`, the entry is gone and `play()` places a call to them (`request_call`).
  `TelegramPhone.incoming` replaces `calls._app.request_call`, so this fails instead.
- A caller who gives up while `play()` runs raises nothing there (only an outgoing call does): watch `DISCARDED_CALL`.
- pytgcalls never sends `phone.receivedCall`. Telegram's documentation calls it optional; ours sends it. Unverified:
  how long the owner's app rings without it, and with it.
- Unverified: everything that needs Telegram. No real incoming call has been tried.
