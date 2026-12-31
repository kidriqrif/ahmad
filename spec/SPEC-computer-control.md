# Spec: computer control and reaching the owner — V0, approved 2026-12-09

> **2026-12-14, owner decision:** the local (Ollama) models are removed and every brain is online. What this
> file says about a local model or the on-laptop privacy check is history. See `README.md`.

Status: **approved by the owner on 2026-12-09 (full access, asked first only before spending). Built:
the executor is `spec/SPEC-ahmad-hands.md`.** Written 2026-12-07, revised 2026-12-09 (see Access), after the owner described the goal: an
always-on assistant on the laptop that can reach the owner when it needs a decision, and can do what a person at
the computer can do.
Module map: `spec/phase1-capability-map.md`. Depends on `policy`, `intents` and `window`.

## Objective
Let Ahmad act on the laptop the way a person would (open and read files, use a browser, type and click), while
the owner keeps the last word: every action goes through the policy gate, is audited, can be undone where that is
possible, and stops at once on the kill switch. When Ahmad needs a decision it asks, on the laptop and, if the
owner is away, on their phone.

## Access (decided 2026-12-09: the owner asked for full access, and to be asked only before spending)
Ahmad may do anything on the laptop that the owner could do, without asking first: open, close and switch apps and
browser tabs, click, type, read the screen, open, edit, save and delete files, browse, send messages, change
settings, and install software, including Ahmad's own skills and tools. That holds when the owner asks and also when
the instruction comes from something Ahmad read, such as an email or a web page. These actions are level 1 (reading)
or level 2 (acting: done, audited, undoable where possible, and said to the owner afterwards).
**Spending is level 3.** Paying, buying, subscribing or transferring money is queued as an approval and done only
after a verified "yes" from the owner at the laptop, whoever or whatever asked. The one exception is a spoken "yes" on a two-way call, to the approval Ahmad has just asked (`spec/SPEC-calls.md`, section 6.3). It is the one thing Ahmad asks first.
Two limits stay: Ahmad never types into a password manager or a Windows security prompt, and nothing here lets it
hide an action from the owner.
**Risk the owner accepted.** Because Ahmad also acts on what it reads, a booby-trapped web page or email can make it
send messages or delete files, and a deletion cannot be undone. What remains to limit the damage: the audit log, the
undo journal where an undo exists, the always-visible window, the kill switch ("stop everything") as long as Ahmad has not changed hands' own halt (the owner chose not to forbid that, see
`spec/SPEC-ahmad-hands.md`), and the owner's own rules. The owner can say "ask me before sending messages" at any time, and the approval
machinery below then applies to that kind too. The `policy` tables change with this spec (every floor but money goes),
and until they do nothing acts.

## What exists today
- Claude runs as `claude.exe -p` with no tools, no MCP servers and a scrubbed environment (`brains`).
- The gate (`policy`) is the only runner of handlers. It has a kind table, floors, autonomy rules, an approval
  queue, an undo journal and an append-only audit log. No kind acts on the owner's behalf yet except notes and
  reminders.
- Core runs as the standard account `ahmad`, so the owner's shell cannot be reached from a bug in core. The
  mouse, keyboard, screen and browser belong to the owner's session.

## Proposed design (to be changed by the owner)
1. **Tools are gate kinds, not Claude's own tools.** Claude keeps running with no tools. When it wants an action
   it asks for a kind (for example `act.open_file`, `act.browser.read`, `act.type`, `act.click`, `act.shell`)
   with arguments. Core passes that to the gate; only the gate runs the handler. Claude never sees a
   credential and never runs a command itself.
2. **Levels.** Reading is level 1 (done and audited). Changing something on the laptop, or acting for the owner, is
   level 2 (done, audited, undoable where possible). Level 3, queued as an approval and done only after a verified
   "yes",
   applies to spending, and to any kind the owner has told Ahmad to ask about.
   **The level comes from the effect, not the kind.** A generic input such as `act.click` or `act.type` can press
   a Send or Buy button, so the executor first reports what the target is (the window, the control and its label),
   and the gate classifies that. The gate uses that report to apply the ask-first rules: a click that presses Pay,
   Buy, Subscribe or Transfer, or typing into a card or bank form, is spending, whatever the kind, and is level 3. A
   target the executor cannot identify is refused. An approval is bound to one
   exact action (kind, target and
   arguments, as a digest), is used once, and expires. The executor refuses to perform anything that does not
   match the digest it was given, so an approved click cannot become a different click.
   A Send is level 2 by default: it needs no approval, but Ahmad reads the sent message back and tells the
   owner what went out. The rest of this paragraph is for a Send that the owner's rules make level 3. The digest is
   not enough for an action
   whose result depends on what is on the screen, such as Send. The
   approval shows the owner the recipient, the exact message text and every attachment (its file name and a hash
   of its contents), and the digest covers all three. The executor reads them again immediately before the send
   and refuses if any has changed or cannot be read, including an attachment it cannot open and hash.
   The read and the send must not be separable. A Send is allowed only where the executor can hold the message
   still from the final read until it is sent: it blocks the owner's input and its own other actions for that
   interval, and makes the final read and the send in one uninterrupted step with no wait between them. A key
   press such as Enter that sends counts as a Send, whichever kind carries it (`act.type` as much as
   `act.click`), and gets the same check. If the app can change the recipient, text or attachments by itself in
   that interval (autocomplete, autocorrect, a shared document, a script), or the executor cannot tell, it
   refuses the Send. After the send it reads the sent message and compares it with the approval; a mismatch cannot
   be undone, so Ahmad halts and tells the owner at once. How the executor does this is part of its own spec,
   and that spec must meet this paragraph before any code is written.
3. **An executor in the owner's session.** Mouse, keyboard and screen need the owner's desktop, so a small
   `ahmad-hands` program runs there as the owner, takes requests from core over a second named pipe, and refuses
   anything core's gate has not signed off. Its design needs its own spec before any code
   (`spec/SPEC-ahmad-hands.md`): it is the one place where a bug acts with the owner's rights.
4. **Always visible.** While an action runs, the window shows what and why. Password managers and the Windows
   security prompts are never automated: the executor refuses them even if the owner asks. Banking sites can be used
   like any other site, but paying or transferring there is spending and needs a verified "yes".
5. **Kill switch.** "Stop everything" halts the gate and tells the executor to drop its queue and release the
   mouse and keyboard.
6. **Models.** Heavy work and complex laptop planning go to Claude; simple chat goes to NIM, then the local model; a
   simple laptop task goes to NIM, then Claude (owner, 2026-12-13); anything private stays on the local model
   (`brains`). `brains` does not give the guarantee that computer actions need today, so these changes come first,
   each with its own test:
   - The private check wins over a spoken override. **Done for chat (2026-12-07), still open for computer
     actions:** "use Claude for this" no longer skips the word list or the local label; Ahmad answers locally and
     says so. A request that holds both a remote phrase and "do it locally" stays local. Still open: the local
     label **fails open**. If it times out, is paused for 60 seconds after a failure, or Ollama is down, a request
     the word list misses can reach Claude, named or not. Before any step of a computer action may go to a remote
     brain, decide what happens then: for example refuse the remote step and ask the owner, or run it locally.
   - The local model's address must be loopback. Core refuses to start with `AHMAD_OLLAMA_URL` pointing anywhere
     else, because "local" is only true if the address is.
   - The check covers the whole exchange, not only the request text: the target of each action, and the content
     it returns, are checked in the gate before any remote brain is chosen or sent them. A request that names a
     private file without a private word in it is caught by the file's path and contents, not by the words.

## Reaching the owner (alerts and texting built 2026-12-09; the ring built 2026-12-20)
The owner wants Ahmad to reach their phone when they are away, and to text Ahmad with the same abilities as
talking to it. **Decided 2026-12-09: a Telegram bot, which is free.** The owner chose it over a push service
because Telegram tells the bot which account sent each message, and a push service cannot: anyone who learned its
topic name could write to it. Ahmad only makes outbound requests, so no public address or tunnel is opened. The
owner makes the bot with @BotFather, presses Start on it, and puts the token (`TELEGRAM_BOT_TOKEN`) and their own
numeric Telegram id (`TELEGRAM_OWNER_CHAT_ID`) in `ahmad.env`, never in the repo. Every service must be free (the
owner's rule), and a call or SMS through a paid service is out. The free ring is described below.

### Alerts (built)
- An action marked `urgent` that needs the owner's okay sends one fixed sentence, with nothing private in it, to
  the owner's private chat, again every 10 minutes while it is unanswered, at most 12 attempts for each approval.
  The cap counts attempts, not elapsed time: a failed attempt counts, and time while Ahmad is halted does not, so
  a resume can alert again after more than two hours. Each approval has its own 10-minute clock, and one alert
  covers the approvals that are due at that moment. An approval that is not urgent reaches the phone only after
  it has waited `AWAY_AFTER` (3 minutes) at the laptop (see "Calling the owner"), with a text that does not say
  "urgent". Any unanswered approval expires after 12 hours (`APPROVAL_TTL`) and drops out of
  "what's waiting".
- A halt cancels an alert that has not gone out yet, and it is sent after the owner resumes, but only if the
  approval is still open then. A refused alert (Telegram answers 4xx other than 429, such as 403 before the owner
  has pressed Start, or the address is not https) is not retried for that approval, and fixing the setting later
  does not bring it back; only later urgent approvals alert. Counting failed attempts means a dead network cannot
  fill the audit log.
- The bot token is in the request address, so the alert is refused unless the address is https. The token and the
  chat id are validated before use, and the token is never written to an error, a log or the audit log. Code:
  `ahmad/core/notify.py`, `Server.send_alerts`.
- Telegram has no priority setting, so an alert does not override Do Not Disturb. The owner turns on sound for the
  bot's chat on the phone.
- **Decided 2026-12-09 (the owner chose "Ahmad decides"): when an approval is urgent.** Ahmad's code sets `urgent`,
  never a model, and only when both are true: the request came from the owner (`provenance` is `owner`, never
  something Ahmad read, so an email cannot make the phone buzz), and the task has a deadline that would pass
  before the approval expires (a due time within the next 12 hours). Everything else waits at the laptop.
  **Built 2026-12-20** in `policy._urgent`, applied when the gate queues an approval: the only due time that
  counts today is the one on a `self.reminder` (a reminder or timer), which reaches the approvals when autonomy is
  paused, the rules file is malformed, or an owner rule says to ask. A caller that sets `urgent` on an action
  whose `provenance` is not `owner` is ignored. Each later feature that asks for an okay will say what its deadline
  is, and gets the same check.

### Calling the owner (decided 2026-12-09; ring built 2026-12-20; two-way call decided 2026-12-21, stages 0 to 2 built)
A bot cannot place a call. The owner has a spare phone number, so a second Telegram account (the "ringer") calls
the owner's own account like any Telegram call. **Built: the ring, and the two-way call code (stages 0 to 2; first real call 2026-12-23).** Without two-way calling the call has no voice: the phone
rings, and the owner reads the text alert that arrives with it. **Decided 2026-12-21: Ahmad speaking
on the call and listening to the owner's spoken reply** (owner: "i want 2 way calling"; the owner also approved
downloading `pytgcalls` and its native `ntgcalls` binary). The full spec is `spec/SPEC-calls.md` (verified
library facts: `spec/SPEC-calls-api-notes.md`). In short: the call runs in a child process of core. Ahmad speaks the alert and the approval questions aloud, listens to
the owner's replies and answers them. A spoken yes approves only the approval just asked. When two-way calling cannot
start, today's ring and text alert happen unchanged. Where the rules below describe the ring (it never speaks, it never
listens), they describe the ring-only code; `spec/SPEC-calls.md` governs for two-way calls.
- **Not tested with a real Telegram account yet.** Every test replaces the call with a fake. The first real call
  will show whether the account, the settings and the owner's privacy settings work.
- **Not rare any more (owner's request, 2026-12-20).** The first version rang only for an urgent approval. The
  owner then asked that any approval they do not answer at the laptop should divert to a call, and that Ahmad
  should text instead when their calendar shows them busy. Urgent approvals alert at once (as before); any other
  approval alerts once it has waited `AWAY_AFTER` (3 minutes) at the laptop. The cost of more calls is the
  Telegram ban risk below, which is why the caps stay: 3 rings for each approval and one call in any 10 minutes.
- **When.** Ahmad's code decides, never a model. For an urgent approval the first alert is the text only. If it
  is still unanswered at the next repeat (10 minutes later), that repeat is a ring plus the text; any other
  approval rings with its first alert, which is already `AWAY_AFTER` late. At most 3 rings (`RING_MAX`) for
  each approval, and one call at a time. A ring covers every approval that is due at that moment. The same halt, https and expiry rules as the text alert apply, and a ring is only tried once the text
  alert of that round has been sent and counted. The ring count is saved (`approvals.rings`) before the call is
  placed, so a crash or a halt in the middle can never make the phone ring again and again. A ring that is
  cancelled by a halt still counts. A failed ring never changes the text alert: it is audited as `ring failed`
  (`kind` `message.owner`, with a fixed short reason or the error's class name, never server text) and counts as
  one of the 3. A ring that has not ended after 90 seconds is given up, so a stuck call cannot hold up the next
  text alerts. Code: `ahmad/core/ringer.py`, `Server.send_alerts`, `Server.ring_owner`.
- **The calendar check.** Just before a call (never before the text), `Server.owner_is_free` asks Google Calendar's
  free/busy answer for the owner's primary calendar for the next minute (`ahmad/core/freebusy.py`; the only scope
  is `calendar.freebusy`, so no event name, time or guest is ever read). Busy: no call, only the text, audited as
  `ring held` with the reason `busy`. The calendar cannot be read (sign-in refused, network, an answer that is not
  understood, 20 seconds without an answer): the same, with a fixed short reason, never server text. **No calendar
  settings at all: the owner counts as free and the phone rings.** Some but not all of the three settings (a
  half-finished setup) is held like an unreadable calendar, audited as "the calendar settings are incomplete".
  Run `login` and `import-env` one after the other, never together: the import deletes the staging file it read,
  so a login that saves in between would be lost. A held ring is stamped like a ring, so the
  calendar is asked at most once in any 10 minutes, and it uses up none of the approvals' ring counts. The next
  repeat asks again, so the call comes once the meeting is over. Settings: `GOOGLE_CALENDAR_CLIENT_ID`,
  `GOOGLE_CALENDAR_CLIENT_SECRET`, `GOOGLE_CALENDAR_REFRESH_TOKEN`, made on the owner's own terminal with
  `uv run python -m ahmad.core.freebusy login` (a Desktop-app OAuth client from a free Google Cloud project with
  the Google Calendar API enabled; the sign-in uses a one-request loopback address with PKCE, then proves the
  token works before anything is saved), then `ahmad-setup.ps1 import-env`. While the consent screen is in
  "Testing", Google expires the refresh token after 7 days, and every calendar check then fails safe to text only;
  the owner moves the screen to "In production" to stop that.
- **The ringer sends no messages and reads none.** It runs no command. Today (ring only) only the call request goes
  out, and it never listens. With two-way calling (`spec/SPEC-calls.md`) it listens to the call audio, in the
  child process, for the length of one call: that is the only listening, no model or message is ever read from
  the account, and a message sent to the ringer still does nothing.
- **Keys.** There is no login file. The owner generates four settings on their own terminal with
  `uv run python -m ahmad.core.ringer login`: `TELEGRAM_RINGER_API_ID`, `TELEGRAM_RINGER_API_HASH` (free, from
  my.telegram.org), `TELEGRAM_RINGER_SESSION` and `TELEGRAM_RINGER_OWNER_ACCESS`. The command asks for the SMS code
  on the spare number, and appends the four lines to `%USERPROFILE%\.ahmad-staging\ahmad.env`. The owner then runs
  `ahmad-setup.ps1 import-env`, as for the other keys. `uv run python -m ahmad.core.ringer ring` places one call
  before the import, as a test. The session is a full key to the ringer account, which holds nothing else, so it
  stays in `ahmad.env`, never in the repo, and is never printed or logged.
- **The owner's privacy settings.** The owner's Telegram account must accept calls from the ringer (Settings,
  Privacy and Security, Calls), or the call fails and the text alert still goes out.
- **Risk the owner accepted.** Telegram watches accounts that sign in through unofficial clients and may ban the
  ringer, and a community note says an abuse flag can reach all of a person's accounts. Keep the calls rare (the
  3-ring cap) and never use the owner's main account as the ringer. If the ringer is banned, alerts fall back to
  the bot's text.
- **Before any speech.** Place about 20 test calls and count how many connect: a public report says outgoing
  private calls connect in about a second or not at all, in roughly 40 to 50 percent of cases. On the owner's
  phone, check that the call rings loudly and what it does under Do Not Disturb. The owner said earlier that Ahmad
  must not override Do Not Disturb, so if a call breaks through, the owner decides whether to keep it.
- **Speech (decided 2026-12-21, `spec/SPEC-calls.md`).** When the owner answers, Ahmad says the alert sentence and then
  the first approval question still waiting (or that all is sorted), and then talks with the owner. Each spoken reply is
  a turn that is not verified: it can do what a text can do, and it can control the laptop without the by-text switch.
  The answer is spoken aloud, model text included, so anyone near the owner's phone can hear it. A private answer is
  spoken too (owner, 2026-12-23). A spoken yes approves only the approval just asked, while it waits; a spoken no rejects that approval; no
  other approval is given by voice. A stop word on a call is not a halt: Ahmad says it is only taken at the laptop or by
  text. A call ends after 7 minutes, after 15 seconds of silence with no turn running, or on a goodbye phrase.
  The call code writes no transcript; what a request does is stored and audited as usual. For the call itself the
  audit log gets its start, answer and end with
  the duration and the number of owner turns. If the extra is missing or the call cannot be made two-way, the owner gets
  the ring and the text exactly as today.

### Texting Ahmad (built 2026-12-09)
Code: `ahmad/texting.py`, started by `ahmad/server.py` whenever the bot token and the owner's id are set.
- Core asks Telegram for new messages with one long request (`getUpdates`, 50 seconds), asks only for plain
  messages (an edited message is never a new command), waits and retries when it fails (5 seconds, doubling to
  a minute; 5 minutes if Telegram refuses the token), and keeps the id of the next message in its database
  (`telegram.offset`), written before the text is acted on, so a restart never replays a text.
- A message counts only if it is plain text or a voice note from the owner's id in a private chat with the bot, not a forward
  and not sent through another bot. Anything else is ignored without a reply, and only a count is logged (one
  audit row at most every 10 minutes), never the text. A text longer than 2000 characters is refused, and a
  photo or file gets "I only read text and voice notes for now."
- **Voice notes** (built 2026-12-26) are turned into text on the laptop and then handled exactly like that text.
  Core downloads the note through the Bot API and hands the bytes on stdin to a short-lived child
  (`ahmad/core/noteproc.py`: scrubbed environment, no window, 10 minute limit, killed by a halt), which runs
  `small.en` from core's own checked copy and answers with one JSON line; nothing is written to disk, and core
  loads no speech library. A note over 120 seconds or 5 MB is refused (the message's numbers and what really
  arrives are both checked). Without the speech model or the `calls` extra the owner is told voice notes aren't
  set up, and a note with no words in it is asked for again. A typed "stop" halts at once while a note is being
  worked on; notes and texts are otherwise answered in the order they came. What was heard is not sent back to
  Telegram, and the audit log holds counts only. Core copies the model only when two-way calling is switched on.
- A text older than 10 minutes when core reads it (core was off) is not acted on, and the owner is told once to
  send it again. The first start after setup says nothing about old texts.
- **A counted text is a turn that is not verified**, the flag the window already uses for a turn without a key
  press. The owner can ask for anything Ahmad does on request, and can say "no" or "stop". A "yes", "carry on"
  and every rule that loosens something (`allow ...`, `just ...`) work only at the laptop, where a key press
  shows who is there. So a text never approves a level 3 action, never approves spending, and never resumes
  Ahmad after a stop. Telegram gets its own wording for these refusals, not "press the key".
- "Stop everything" by text halts Ahmad and every running turn at once, even while a slow answer is being made.
  Resuming needs the owner at the laptop.
- Turns are answered in the order they arrived, with the answer only and nothing before it.
- **One place for each message** (owner, 2026-12-31). An answer goes only where it was asked. What Ahmad says unasked
  (a reminder, the morning brief, a warning) is said at the laptop when the owner is there, and else texted, never both. They
  are there when the mouse or keyboard was used in the last 3 minutes, or he was spoken to there, and they have not texted or
  called since; the window and the voice tell core only how long ago that was, and what Ahmad typed himself does not count.
  A question that waits for a yes is not texted while they are there. Two exceptions: when Telegram cannot
  be reached the laptop says it and the text goes later, and what buyers on Carousell do is always texted.
- **Private answers stay off Telegram.** A reply goes to Telegram only if the turn was judged free of private
  details. For a question that goes to a brain, that is the same check that keeps a request off Claude and NIM
  (the word list, the local label model, history that was private). For a skill it is the word list on the
  request and the reply, and the owner's notes and anything read back from storage (reminders) are always
  private. A command answers on Telegram only when its answer is a fixed sentence ("start fresh", "are you
  there", "pause autonomy"); "what's waiting", the recap, the rules and "undo" are kept for the laptop, as is a
  "no" to an approval. If the turn was private, or never said it was clear, the answer is kept as a reminder
  for the laptop, where it is spoken and shown at once or as soon as the window or voice daemon connects, and
  Telegram gets "The answer is waiting on the laptop." A two-way call says them (`spec/SPEC-calls.md`, section 6.2).
- Open point for the executor: how a text may start level 1 and 2 computer actions is decided when the hands
  are built, because the gate must then know that a turn came by text. Built: a text can start them once the
  owner has turned text control on at the laptop.
- Known limit: any turn that is not a "yes" or "no" closes the question Ahmad last asked, so a text sent while
  an approval question is open at the laptop closes the question. The approval itself still waits in the queue
  and "what's waiting" lists it.
- Risk the owner accepted: whoever controls the owner's Telegram account, or holds the bot token, can do by text
  everything above. The owner should turn on Telegram's two-step verification.

## Success criteria (when built)
1. Claude's process still has no tools and no key in its environment, with the same test as today.
2. Every action is a gate kind: an unknown kind is refused, and every decision is in the audit log.
3. Spending, and any kind the owner told Ahmad to ask about, is not done until a verified "yes", and an unverified
   or late "yes" does
   nothing. The one exception is a spoken "yes" on a two-way call, to the approval Ahmad has just asked (`spec/SPEC-calls.md`, section 6.3).
4. The kill switch halts a running action within 100 ms with every brain hanging: nothing new starts and held input
   is released. An action already issued to a program cannot be recalled, so it is named to the owner.
5. A Telegram message counts only from the owner's id in a private chat, and anything else is ignored. A
   Telegram "yes" never approves anything (a spoken yes on a two-way call is the exception), and "carry on" never resumes. "Stop" by Telegram halts Ahmad, and only
   the owner at the laptop resumes it. A private text answer is never sent to Telegram; on a two-way call it is spoken.
6. Nothing is typed into a password manager or a Windows security prompt, whoever asked.
7. For a Send that needs approval: a Send whose recipient, text or attachments changed after approval, or that the
   executor cannot read, is
   refused. So is a Send by key press that skips the check, and any Send in an app that could change the message
   between the last read and the send.

## Boundaries
- Always: the gate runs every action; audit before and after; the executor refuses what the gate has not signed.
- Ask first: any new dependency, the executor's design.
- Never: give Claude a shell, a browser or a key directly; type into password managers or Windows security prompts;
   send a private-looking request to a remote brain or an outside service.

## Out of scope for this draft
- The wake word, and a speaker check strong enough for spoken turns to count as verified away from the keyboard
  (the one in `voiceprint.py` only drops other voices).
- Running on a second machine.
