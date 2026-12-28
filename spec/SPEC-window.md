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
- **Reminders.** The window subscribes to alerts when it connects. A due reminder appears in the transcript, with
  the system sound, on the pill (below) or, when the window is in front already, on its Message page. The voice
  daemon, if running, also speaks it. Core marks it delivered when any subscriber took it.
- **Reconnecting.** If core is not up, or restarts, the window says so once and tries again every 5 seconds. A line
  typed while there is no connection is not sent; the window says it could not reach Ahmad's background service
  ("core" in this spec: the owner-facing text never says core).
- **Closing it** hides it in the system tray (owner, 2026-12-24). A click on the icon there opens it again, and a right
  click offers Open and Quit. It also comes back on "show the dashboard" or a click on the pill.
  A second start opens the one that is running. If Windows does not take the icon, closing puts it on the taskbar.
- **The icon** is the moon of the painting (`ahmad/ahmad.ico`): tray, title bar, taskbar and startup shortcuts.

## Home and the tabs that come and go (changed 2026-12-23, owner request)
- **Permanent pages.** Home, then Chat. Home shows Ahmad's state, what comes next and a few figures (see Look). The dot
  beside the state is green running, amber while an approval waits or the data is not understood, red halted, grey not
  reachable. Details is in the menu (also F2), and so is "Exit full screen" (also F11).
- **Full screen** (owner, 2026-12-23). The program starts full screen. F11 or the item in the menu turns it off and on;
  Escape closes the page in front, or leaves full screen from Home and Chat. Another program still opens over it.
- **What is said aloud is not written out** (owner, 2026-12-24: "i dont want it writing out everything it says and
  everything i say"). Core sends no copy of a voice turn to the window: no page opens for it, and the Chat transcript
  holds only typed lines, their answers and alerts. The Answer page and the line that showed its time are gone.
- **List** opens for "show my reminders" or "show my videos", asked or picked in the menu, with no menu beside it.
- **Ahmad** (owner, 2026-12-26) is in the menu and opens for "open the Ahmad tab". It shows his state, whether each
  thing he does unasked is on or off, and how many lessons he has kept from laptop jobs (never their text). It changes
  nothing: the owner tells him, such as "turn off the morning brief".
- **Your okay** is open while approvals wait: how many, whether any is urgent, and "Ask me what's waiting."
  Never what an approval would do.
- **Message** opens for an alert (a reminder, a nudge, a held answer) and shows it large, with no menu; a later one joins it,
  newest first, at most five. The text also goes to the Chat transcript. While the window is not in front, the pill shows it.
- **Video** opens when a video becomes uploaded or failed after the window first got data (never for old ones),
  with a button to open an uploaded one (https only).
- **Stopped** is open while Ahmad is halted ("Halted. Say 'carry on' to resume."; no cause is named), not
  reachable ("Ahmad's background service is not reachable") or answering with data the window cannot draw
  ("Dashboard data not understood", logged once per run). Never before the first answer.
- **Details** opens only on request and holds the rest: status, uptime, which services are set up, approvals,
  the next 5 reminders, videos (a double click opens one), and the last 24 hours of activity, with plain words
  for known kinds and decisions; unknown ones are shown as they are. Before the first answer it says "Waiting
  for Ahmad..." with blanks.
- **Closing.** Your okay and Stopped close when the reason is over. Message and Video close after 30 seconds as
  the selected tab of the focused window, never before. List closes 30 seconds after it was asked for, seen or not,
  because its rows are not kept up to date. Each has a Close control; Ctrl+W closes the selected one,
  Escape closes Details. One closed by hand stays closed until something new happens (more approvals, a new
  alert or video, a different outage).
- **Switching.** A new tab is selected, unless the owner is in the chat entry (with a draft, or with the window
  focused, where an okay is often answered): then it is only marked with a dot. Closing the selected tab returns to the one before it, otherwise Home.
  None of them raises the window.
- **How it gets the data.** One new pipe message: the window sends `{"type": "dash", "id": n}` and core answers
  once with `{"type": "dash", "id": n, "data": {...}}`. The window asks every 5 seconds while it is open (the tabs
  need the answer), one request at a time, first once its first try to connect has ended. Core builds the answer in `ahmad/core/dash.py` from its own database, so the owner's account never
  reads the database.
- **What it never shows.** Only counts, states, times, kinds, the owner's own reminder text and video titles.
  Never the audit detail, what an approval would do, a target, typed or screen text, a key, a token or an address.
  Asking does not write an audit row (it would flood the log). Times show as "HH:MM" for today and as
  "21 Dec 09:30" for any other day. The Details page also shows one line per switched-on crossposting platform
  (posted, waiting, failed). Reminders are the owner's own reminders only (not held answers or nudges), each cut
  to 200 characters so one answer always fits the pipe's line limit.
- **No new dependency, no listener.** Tk and ttk only, over the existing pipe. A web page on localhost was
  rejected because it needs a network listener.
- **Other pages on request** (owner, 2026-12-23). "Show the chat", "show details", "show my reminders" and "show my videos"
  work the same way as the dashboard below; the phrases are `intents.PAGES`, and `what` names the page.
- **Opening it on request** (owner request: "ahmad should pull it up when i ask it to"). When the whole
  utterance, typed or spoken, is "show the dashboard", "open the dashboard", "pull up the dashboard", "bring up
  the dashboard", "show me the dashboard" or "dashboard" (with "please", "ahmad" or "hey ahmad" around it), core
  handles it inline in `ahmad/server.py`, like "stop everything": no brain sees it and it is not a new action
  kind. It needs a verified speaker (a hotkey press, and the computer not being worked); otherwise core says
  "I can only show that to you, and I could not confirm it is you." and sends nothing to any window. A verified
  request sends `{"type": "show", "what": "dashboard"}` to every connected window and voice client subscribed to
  alerts, the asker included, each with a short time limit so a stuck client
  cannot hold the answer up, then replies "Opening the dashboard.". The window selects Home when it
  gets the message (`CoreClient.on_show`). It works while halted. It only displays, so there is no audit row, and
  the phrase is never logged. It is not an answer, so, like any other turn, it closes a question Ahmad has just
  asked (an approval or a learning offer), whether or not the speaker is verified. A queued approval stays queued,
  and "what's waiting" asks about it again.
- **Later.** A stop
  button and approval buttons stay out of scope until the owner asks (this spec's "Ask first").

## The pill (added 2026-12-26, owner)
A small pane of glass at the top middle of the screen (`ahmad/pill.py`), instead of the whole window coming forward. In the tray, on the
taskbar or behind another program, the window stays as it is when Ahmad answers (owner, 2026-12-26). Only the owner
brings it up: the icon, a click on the pill, or asking for a page.
- **What it shows,** one thing at a time, in this order: the newest alert (with "+2" when two more wait); "Working on
  your laptop"; the next timer with the time left, or a reminder in its last ten minutes. Never which job he works on.
- **When.** Only while the window is not in front, and never over a full-screen game, video or presentation (Windows is
  asked): an alert waits until the screen is free. Nothing is counted down while Ahmad is halted or not reachable.
- **Clicks.** A click opens the window, for an alert on its Message page. The cross puts that one thing away, and
  the next shows. An alert stays until one of the two, because the owner may be away.
- **It keeps out of the way.** It does not take the keyboard focus and has no taskbar button. It has no title, so
  Ahmad's hands do not list it. It is asked with the dashboard, every 5 seconds, so a shorter job may not show.
- **Data.** `core.working` in the dashboard answer: whether Ahmad is working the laptop, and nothing about how.

## Look (changed 2026-12-24, owner: away from the Jarvis style; a painting and smoked glass, and some data is fine)
- **The painting** is Van Gogh's "The Starry Night" (owner's choice), one JPEG in the package (`ahmad/starry-night.jpg`,
  public domain, Google Art Project, from Wikimedia Commons). It fills the window, cut to fit. Without the file the
  page is plain dark blue.
- **Glass.** Everything to read is on a pane: the painting, softened, under a dark tint with a fine light edge. The tint
  is strong enough for 4.5 to 1 contrast over white paint (tested). Drawn with Windows' GDI+ (`ahmad/gdip.py`) into
  pictures that Tk shows; no new dependency. Tables and the transcript stand on a plain dark surface.
- **Home** has a greeting with Ahmad's state, the next three reminders, a "Talk to Ahmad" bar that leads to the chat, and
  four cards: your okay, videos today, the last 24 hours, connections. They sit low, so the sky stays open. With no
  answer from core the cards show dashes, never old figures.
- **The menu** is a pane down the left side: Home, Chat, Reminders, Videos, Details, then pages that came up by
  themselves, and full screen at the foot. Mouse, or Tab to it, then Up, Down and Return. List, Message and Video hide it.
- **A stage** (`hud.Stage`) is a page for one thing on one pane. Long text gets smaller, and in the end is cut; the
  chat has it all. That Ahmad is listening or speaking is not shown: the voice program does not tell the window.
- **Motion.** None.
- **Type.** Bahnschrift, or Segoe UI. Sentence case. The pages that come and go hold one
  large text in the middle.
- **Readable.** Any text that carries meaning has a contrast of at least 4.5 to 1 against the colour behind it
  (tested).
- **Tables.** A cell too long for its column ends in an ellipsis, and shows whole again when the column is wider.
- **Keyboard.** Ctrl+Tab and Ctrl+Shift+Tab switch tabs; controls, tables and the transcript
  take the focus and show a yellow edge. Enter in the entry sends, and Enter on a video opens it.
- **Sharpness.** The window and the pill draw in the display's real pixels (`hud.sharp`), so nothing is blurred at 125% or
  150%. Sizes in the code are for 100% and go through `hud.px`; fonts are in points. A second display with other scaling is
  still stretched by Windows.
- **Size.** Out of full screen the window is 1180 by 760 (at 100%), or smaller on a smaller screen, and cannot be made smaller than the
  Details page needs.

## What the window does when core says "show the dashboard" (added 2026-12-21)
- **The message** is the one described under "Opening it on request" in the Home section above. The window
  hears it through `CoreClient.on_show`, which queues it for the main thread like every other line from core.
- **What the window does.** It selects Home, asks core for fresh data at once (so it also refreshes
  when the tab was already selected; if a request is already out, it asks once more when that one lands, so the
  data shown is never older than the instruction), and comes to the front: restored if minimized, raised above other windows
  for 2 seconds, without the system sound and without switching to another tab. Any other `what` is ignored,
  with no note in the transcript.
- **Not the same as a reminder.** A reminder is something to tell, so it goes to the transcript, the Message tab and the pill, and rings.
  This answers something the owner just said, so a sound would only be noise.

## Success criteria (all tested)
1. A typed line reaches a real core server, and the answer appears in the transcript after the line, with the
   entry emptied.
2. A due reminder appears in the transcript and on the pill. An ordinary answer does not.
3. With no core serving the pipe, a typed line gets a "couldn't reach" note and nothing crashes.
4. The window connects by itself when core starts after it.

## Boundaries
- Always: talk to core only through the pipe; Tk calls only on the main thread.
- Ask first: buttons that approve or loosen anything, any dependency, a
  dashboard that shows anything beyond what the "Home and the tabs" section lists.
- Never: import numpy or the speech models; send a line marked verified from anything but this keyboard.

## Out of scope (deferred)
- A stop button and buttons for waiting approvals. "Stop everything" and "what's waiting" work typed.
- Reaching the owner away from the laptop: see `spec/SPEC-computer-control.md`.
