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
  typed while there is no connection is not sent; the window says it could not reach Ahmad's background service
  ("core" in this spec: the owner-facing text never says core).
- **Closing it** closes the program. The shortcut starts it again at the next sign-in.

## Dashboard tab (added 2026-12-21, owner request: "a dashboard with everything showing")
- **What it is.** A second tab next to the chat, read-only: a status dot (running, halted, or Ahmad's
  background service not reachable), uptime, which services are set up (Telegram, Calendar, YouTube, Phone ring,
  Image maker; the last two are the Telegram ringer and the NVIDIA image key: a filled dot
  when core has the settings for it, an empty one when not; it does not say the service answers), approvals
  waiting (how many, how many urgent, how long the oldest has waited), the next 5 reminders, the video factory
  (privacy setting, uploads today out of the cap, counts by state, the last 6 videos with a link that opens in
  the browser on a double click; one muted line under that table always says "Double-click a video to open it."),
  and the last 24 hours of activity (totals, refused, failed, and the last 12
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
- **When core cannot answer.** A grey "Ahmad's background service is not reachable" if core does not answer or
  answers with no data, and an amber "Dashboard data not understood" if it answers with data the window cannot
  draw (logged once per run), so the two read differently at a glance. In both the dot has the colour of the words
  and every number is a "-". When Ahmad is halted the line reads "Halted. Say 'carry on' to resume." It names no
  cause, because "stop everything" and the computer-control hands brake both halt Ahmad. Before the first answer there is no verdict yet: a dim "Waiting
  for Ahmad..." and the same blanks. A table with nothing in it says "No videos yet" or "No activity in the last
  24 hours", but only when core really sent an empty list. A reminder that arrives while this tab is showing
  switches the window to the chat tab first, so it is seen.
- **No new dependency, no listener.** Tk and ttk only, over the existing pipe. A web page on localhost was
  rejected because it needs a network listener.
- **Opening it on request** (owner request: "ahmad should pull it up when i ask it to"). When the whole
  utterance, typed or spoken, is "show the dashboard", "open the dashboard", "pull up the dashboard", "bring up
  the dashboard", "show me the dashboard" or "dashboard" (with "please", "ahmad" or "hey ahmad" around it), core
  handles it inline in `ahmad/server.py`, like "stop everything": no brain sees it and it is not a new action
  kind. It needs a verified speaker (a hotkey press, and the computer not being worked); otherwise core says
  "I can only show that to you, and I could not confirm it is you." and sends nothing to any window. A verified
  request sends `{"type": "show", "what": "dashboard"}` to every connected window and voice client subscribed to
  alerts, the asker included, each with the same short time limit as a mirrored voice line so a stuck client
  cannot hold the answer up, then replies "Opening the dashboard.". The window opens the Dashboard tab when it
  gets the message (`CoreClient.on_show`). It works while halted. It only displays, so there is no audit row, and
  the phrase is never logged. It is not an answer, so, like any other turn, it closes a question Ahmad has just
  asked (an approval or a learning offer), whether or not the speaker is verified. A queued approval stays queued,
  and "what's waiting" asks about it again.
- **Later.** The crossposting platforms (spec/SPEC-uploads.md, section 8) add rows to the video card. A stop
  button and approval buttons stay out of scope until the owner asks (this spec's "Ask first").

## Look (added 2026-12-21, owner request: a Jarvis-style design; made plainer the same day: "less fluff")
- **What it looks like.** Both tabs share one plain dark look: a near-black navy background, cyan for numbers and
  headings, Consolas (or the machine's fixed-width font), big numerals for counts, and the dark tables. Every
  panel is a single 1 px border line with a small capital title. The header is a status dot and the
  status words on one row, the uptime under them, and the five service names, each with a filled or an empty dot.
  Uploads of today against the daily cap is the text "2 of 3 today", in amber once the cap is used. The status
  colours keep their meaning: green running, red halted, grey not reachable or not set up, amber data the
  window cannot read. Refused and urgent turn amber, failed turns red, and only above
  zero. Every pixel carries data or gives structure: no animation, no glow, no corner marks, no letter-spaced
  titles. The look changes no data and adds no button.
- **Readable.** Any text that carries meaning has a contrast of at least 4.5 to 1 against the colour behind it
  (tested for every text colour on every background it is used on). Only the thin border lines are dim.
- **Tables.** A cell that is too long for its column ends in an ellipsis, and shows whole again when the column
  gets wider, also after a column separator is dragged (the fit runs when the mouse button is let go). Bursts of
  resizes make one fit, and a fit still waiting when the window closes is cancelled, so Tk reports no error.
  Tk has no row lines, so every second row is shaded instead.
- **Keyboard.** The tabs are the notebook's own: Ctrl+Tab and Ctrl+Shift+Tab switch tabs from anywhere, and Left and
  Right do it while the tabs have the focus. A table that has the focus gets a cyan edge, as do the tabs. Tab
  reaches the entry first and then the transcript, which also gets a cyan edge while it has the focus, so the
  keyboard can scroll it, and Shift+Tab goes back from the transcript to the entry. Enter in the entry still sends.
- **Tk only.** The palette and the one small widget (the bordered panel) live in `ahmad/hud.py`. They use Tk and ttk from the
  standard library (the `clam` theme, so that table colours apply on Windows); no canvas, no image file, and
  nothing is added to the dependencies. The title bar stays the system's own (light).
- **No animation.** The window's only timers are the 100 ms pump that moves what the pipe thread queued into the
  window, and the 5 second dashboard refresh (which runs only while the Dashboard tab is on screen), plus a one-shot
  2 second timer after the window is raised, which drops its always-on-top. All are cancelled on close (tested).
- **Size.** The window opens at 1180 by 760 pixels, or smaller if the screen is smaller, and cannot be made
  smaller than its content (as far as the screen allows), so no panel is cut off.

## What the window does when core says "show the dashboard" (added 2026-12-21)
- **The message** is the one described under "Opening it on request" in the Dashboard section above. The window
  hears it through `CoreClient.on_show`, which queues it for the main thread like every other line from core.
- **What the window does.** It selects the Dashboard tab, asks core for fresh data at once (so it also refreshes
  when the tab was already selected; if a request is already out, it asks once more when that one lands, so the
  data shown is never older than the instruction), and comes to the front: restored if minimized, raised above other windows
  for 2 seconds, without the system sound and without switching to the Chat tab. Any other `what` is ignored,
  with no note in the transcript.
- **Not the same as a reminder.** A reminder is text for the transcript, so it goes to the Chat tab and rings.
  This answers something the owner just said, so a sound would only be noise.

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
