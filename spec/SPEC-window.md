# Spec: window — V1

Status: implemented on `agent-staging` (2026-12-07). Tested against a real core server over a test pipe, with a
real Tk window; not yet run for days at a time on the owner's laptop. Module map: `spec/phase1-capability-map.md`.
Commands, layout, code style and secrets rules are inherited from `spec/SPEC-phase0.md`.

## Objective
Give the owner a way to type to Ahmad. The owner's laptop runs Ahmad around the clock, so the window can stay
open in the foreground. It is a second owner-side frontend next to the voice daemon, and it was chosen
over making a chat service the main frontend (owner decision, 2026-12-07: a program on the laptop). A Telegram bot
is a separate channel for alerts and texts when the owner is away (`spec/SPEC-computer-control.md`).

## Behaviour
- **Where it runs.** As the owner, never as `ahmad`, started at sign-in by the `Ahmad window` shortcut that
  `ops/install-voice.ps1` adds beside `Ahmad voice`. It uses the voice frontend's venv and needs none of its
  speech models. Log: `%LOCALAPPDATA%\Ahmad\window.log`.
- **How it talks.** Only through the named pipe, with `CoreClient`, so it gets the same checks as the voice
  frontend: it refuses a pipe that core's account did not make, and core answers only the owner's account.
  No new dependency: Tk ships with Python. The pipe name is the default, or `AHMAD_PIPE` from the owner's own
  environment (see the README); the window cannot read `ahmad`'s `ahmad.env`.
- **Typing.** One entry line and a read-only transcript. Enter sends the line. A line over 2000 characters, which
  core would cut off, is not sent: the window says so and keeps the text in the entry to be shortened. Everything Ahmad says for that line
  appears as `ahmad: ...`, in order. "Stop everything" typed here halts, exactly as on the pipe: core handles it
  inline, with no brain.
- **Verified speaker.** A typed message counts as verified, like a hotkey press (owner decision, 2026-12-07). It
  is typed at the owner's own keyboard in the owner's own session. As with the hotkey, a program already running
  as the owner could pose as the window and send the same lines.
- **Reminders.** The window subscribes to alerts when it connects. A due reminder appears in the transcript, and
  the window comes to the front: raised above other windows for 2 seconds, with the system sound. The voice
  daemon, if running, also speaks it. Core marks it delivered when any subscriber took it.
- **Reconnecting.** If core is not up, or restarts, the window says so once and tries again every 5 seconds. A line
  typed while there is no connection is not sent; the window says it could not reach core.
- **Closing it** closes the program. The shortcut starts it again at the next sign-in.

## Dashboard tab (added 2026-12-21, owner request: "a dashboard with everything showing")
- **What it is.** A second tab next to the chat, read-only: a status dot (running, halted, or core not
  reachable), uptime, which services are connected (Telegram, calendar, YouTube, ringer, NVIDIA), approvals
  waiting (how many, how many urgent, how long the oldest has waited), the next 5 reminders, the video factory
  (privacy setting, uploads today out of the cap, counts by state, the last 6 videos with a link that opens in
  the browser on a double click), and the last 24 hours of activity (totals, refused, failed, and the last 12
  entries: time, who, kind, decision).
- **How it gets the data.** One new pipe message: the window sends `{"type": "dash", "id": n}` and core answers
  once with `{"type": "dash", "id": n, "data": {...}}`. The window asks every 5 seconds, only while the tab is
  showing. Core builds the answer in `ahmad/core/dash.py` from its own database, so the owner's account never
  reads the database.
- **What it never shows.** Only counts, states, times, kinds, the owner's own reminder text and video titles.
  Never the audit detail, what an approval would do, a target, typed or screen text, a key, a token or an address.
  Asking does not write an audit row (it would flood the log). Times show as "HH:MM" for today and as
  "21 Dec 09:30" for any other day. The videos card also shows one line per switched-on crossposting platform
  (posted, waiting, failed). Reminders are the owner's own reminders only (not held answers or nudges), each cut
  to 200 characters so one answer always fits the pipe's line limit.
- **When core cannot answer.** A grey "Core not reachable" if core does not answer or answers with no data, and a
  grey "Dashboard data not understood" if it answers with data the window cannot draw (logged once per run). A
  reminder that arrives while this tab is showing switches the window to the chat tab first, so it is seen.
- **No new dependency, no listener.** Tk and ttk only, over the existing pipe. A web page on localhost was
  rejected because it needs a network listener.
- **Later.** The crossposting platforms (spec/SPEC-uploads.md, section 8) add rows to the video card. A stop
  button and approval buttons stay out of scope until the owner asks (this spec's "Ask first").

## Success criteria (all tested)
1. A typed line reaches a real core server, and the answer appears in the transcript after the line, with the
   entry emptied.
2. A due reminder appears in the transcript and summons the window. An ordinary answer does not.
3. With no core serving the pipe, a typed line gets a "couldn't reach" note and nothing crashes.
4. The window connects by itself when core starts after it.

## Boundaries
- Always: talk to core only through the pipe; Tk calls only on the main thread.
- Ask first: a tray icon (needs a dependency), buttons that approve or loosen anything, any dependency, a
  dashboard that shows anything beyond what the Dashboard tab section lists.
- Never: import numpy or the speech models; send a line marked verified from anything but this keyboard.

## Out of scope (deferred)
- A stop button and buttons for waiting approvals. "Stop everything" and "what's waiting" work typed.
- A tray icon. The laptop is dedicated to Ahmad, so a plain window on the screen is enough.
- Reaching the owner away from the laptop: see `spec/SPEC-computer-control.md`.
