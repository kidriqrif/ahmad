# Spec: computer control and reaching the owner — V0, approved 2026-12-09

Status: **approved by the owner on 2026-12-09 (full access, asked first only before spending). Nothing here is
built, and nothing gives Claude any tool until the executor, specified in `spec/SPEC-ahmad-hands.md` (approved
2026-12-09), is built.** Written 2026-12-07, revised 2026-12-09 (see Access), after the owner described the goal: an
always-on assistant on the laptop that can reach the owner when it needs a decision, and can do what a person at
the computer can do.
Module map: `spec/phase1-capability-map.md`. Depends on `policy`, `intents` and `window`.

## Objective
Let Ahmad act on the laptop the way a person would (open and read files, use a browser, type and click), while
the owner keeps the last word: every action goes through the policy gate, is audited, can be undone where that is
possible, and stops at once on the kill switch. When Ahmad needs a decision it asks, on the laptop and, if the
owner is away, somewhere the owner can answer.

## Access (decided 2026-12-09: the owner asked for full access, and to be asked only before spending)
Ahmad may do anything on the laptop that the owner could do, without asking first: open, close and switch apps and
browser tabs, click, type, read the screen, open, edit, save and delete files, browse, send messages, change
settings, and install software, including Ahmad's own skills and tools. That holds when the owner asks and also when
the instruction comes from something Ahmad read, such as an email or a web page. These actions are level 1 (reading)
or level 2 (acting: done, audited, undoable where possible, and said to the owner afterwards).
**Spending is level 3.** Paying, buying, subscribing or transferring money is queued as an approval and done only
after a verified "yes" from the owner at the laptop, whoever or whatever asked. It is the one thing Ahmad asks first.
Two limits stay: Ahmad never types into a password manager or a Windows security prompt, and nothing here lets it
hide an action from the owner.
**Risk the owner accepted.** Because Ahmad also acts on what it reads, a booby-trapped web page or email can make it
send messages or delete files, and a deletion cannot be undone. What remains to limit the damage: the audit log, the
undo journal where an undo exists, the always-visible window, the kill switch ("stop everything", or moving the
mouse), and the owner's own rules. The owner can say "ask me before sending messages" at any time, and the approval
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
   mouse and keyboard. Moving the real mouse also stops it.
6. **Models.** Planning and the heavy work go to Claude; simple chat goes to NIM, then the local model; anything
   private stays on the local model (`brains`). `brains` does not give the guarantee that computer actions need
   today, so these changes come first, each with its own test:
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

## Reaching the owner (decided, not built)
The owner wants Ahmad to reach their phone when they are away from home. The owner dropped Telegram on
2026-12-07. Every way of doing this sends a short message through an outside service, and every reply from a phone
is an input from outside the laptop, so it has to be treated as less trusted than a key press. Prices and limits
change, so check them before choosing.

| Option | Setup | Reply path | Notes |
|---|---|---|---|
| Push notification service (such as ntfy or Pushover) | an app on the phone and a secret topic or key | none, or a link back | Simple, one-way. The owner answers at the laptop or by calling in. |
| SMS or voice call (such as Twilio) | a phone number, an account and keys, usually paid | a reply text, or spoken or keyed digits | Closest to a call to the phone. Replies need a public address, or polling. |
| Email (Gmail keys are already in the env template) | an app password | a reply email | Slow, but no new account. Easy to spoof, so replies need a code. |

Proposed rule for any phone reply: it counts as **unverified**, so it can only tighten: say no, stop, or ask for
more. It cannot approve or loosen anything, and it is acted on even without a code, because doing less is the safe
direction (the same rule as in `SPEC-intents.md`). A code that arrives inside the notification proves nothing,
since anyone who can read the notification can quote the code back. If the owner chooses to let a phone "yes"
approve a level 3 action, it must come through a channel that authenticates the sender independently of the
notification (the service's own verified sender or a signed reply), and carry a one-time code that reached the
owner by a different route, such as the laptop screen. Ahmad asks one question at a time. Each question has its
own code, valid for that question only, used once, and expiring after a few minutes; a reply is matched to the one
open question and does nothing if it names another, repeats a used code, or arrives after the question closed.
The one exception is "stop": a stop from the phone halts Ahmad at once, with or without a code and whether or not
a question is open, including while an approved action is running. A false stop only stops Ahmad, which is the
safe direction (as in `SPEC-intents.md`), and only the owner resumes, at the laptop. The notification never
contains the text of anything that looks private.

**Decided on 2026-12-07.** The owner told Claude to choose, so this is a default the owner can change:
- **Every service must be free** (the owner's rule, same day). **Step one is a push notification from a free
  service**, such as ntfy, whose hosted tier is free. Limits of the anonymous ntfy.sh tier, read from
  `https://ntfy.sh/v1/account` on 2026-12-07 (they can change; check again before building): 250 messages a day per
  IP address, messages kept 12 hours, no phone calls, 5 emails a day, 20 MB of attachments in total and 2 MB per
  file, and a burst limit of about 60 messages within a few seconds (it answers 429 above that). Ahmad sends the
  alert again until the owner acknowledges it, so the service does not need a repeat feature of its own, but the
  repeats are capped well under the daily limit: for example one repeat every 10 minutes for at most 2 hours per
  question, then it stops and says so on the laptop screen. ntfy also limits plain requests (its documented
  default is a burst of 60, then one more request every 5 seconds; ntfy.sh's own values are not published), so
  replies are read from one long-lived streaming subscription to the topic, not from frequent polling. If the
  daily limit is ever reached, Ahmad logs it and shows it on the laptop rather than retrying. Ahmad only makes
  outbound requests, so no public address or tunnel is opened on the laptop. The owner's acknowledgement and any
  reply are read from a second secret topic that the phone posts to, with tap buttons for "no", "stop" and
  "tell me more". Ahmad listens to it the whole time it is up, not only while a question is open, so a "stop" from
  the phone arrives with no question open too. It holds one streaming connection open and reconnects when it
  drops. Every message has an id: core stores the id of the last message it handled, resumes from that cursor after
  a reconnect or a poll, and never handles the same id twice, so a replayed old "stop" cannot halt Ahmad again
  after the owner resumes it. The service keeps messages for 12 hours only. Core saves when it last read the topic
  successfully, by stream or by poll, and moves that time forward only after every message in the read has been
  handled (a "stop" applied and the halt saved). A crash between reading and handling then leaves the old time,
  and the cursor still points before the unhandled message. The time of the last message is not used, so a quiet
  topic is not a gap. If more than 12 hours pass without such a read (time when Ahmad itself was switched off
  counts), a "stop" may have expired unread, so core halts as if it had heard "stop" and says so on the laptop
  screen. Only the owner at the laptop can resume it, and it then asks again any question still open. If the stream
  cannot be kept up, it falls back to polling at a rate chosen against the free
  limits, with the same cursor, and the owner is told the delay. Replies stay tighten-only (see the rule above), so
  the owner still answers
  any approval at the laptop. Anyone who learns the topic name could send "stop", which only halts Ahmad; the
  names are secrets kept in `ahmad.env`, never in the repo.
- **A real call (SMS or voice) is dropped unless a free way exists**, because such services usually cost money
  and need a public address for the replies. Ahmad asks the owner before anything that could cost money.
- **A phone "yes" never approves a level 3 action.** Phone replies stay tighten-only, as proposed above, so the
  authenticated-channel option is not built.
- **Built 2026-12-09 (the owner chose ntfy and asked for the simple version): a one-way push for urgent
  approvals.** An action marked `urgent` that needs the owner's okay alerts the phone at max priority with one
  fixed sentence that holds nothing private, again every 10 minutes while it is unanswered, at most 12 attempts
  for each approval. The cap counts attempts, not elapsed time: a failed attempt counts, and time while Ahmad is
  halted does not, so a resume can alert again after more than two hours. Each approval has its own 10-minute
  clock, and one alert covers the urgent approvals that are due at that moment, so a new approval can alert less
  than 10 minutes after the last alert. Approvals that are not urgent never reach the phone; they wait at the
  laptop. Any unanswered approval expires after 12 hours (`APPROVAL_TTL`), drops out of "what's waiting" and
  nothing happens. A halt cancels an alert that has not gone out yet, and it is sent after the owner resumes,
  but only if the approval is still open then: one that was answered or expired during the halt is not alerted.
  A refused alert (the phone service answers 4xx other than 429, such as 403, or the address is not https) is
  not retried for that approval, and fixing the setting later does not bring it back; only later urgent
  approvals alert. Counting failed attempts means a dead network cannot fill the audit log. The alert is refused
  unless the ntfy
  address is https, because the secret topic name is part of the address. The topic name is a secret in
  `ahmad.env` (`NTFY_TOPIC`), validated, and never written to an error, a log or the audit log. Code:
  `ahmad/core/notify.py`, `Server.send_alerts`.
  **Not built:** the second topic, the reply stream, the cursor, the 12-hour gap halt and "stop" from the phone,
  because they exist only to carry replies and this version has none. They stay here as the design if the owner
  ever wants them. Also not built: the laptop message when the alerts give up (the approval just waits until it
  expires after 12 hours, and "what's waiting" lists it until then), and any caller that sets `urgent` (no skill
  needs it yet).
- **Decided 2026-12-09 (the owner chose "Ahmad decides"): when an approval is urgent.** Ahmad's code sets `urgent`,
  never a model, and only when both are true: the request came from the owner (`provenance` is `owner`, never
  something Ahmad read, so an email cannot make the phone buzz), and the task has a deadline that would pass
  before the approval expires (a due time within the next 12 hours, `APPROVAL_TTL`). Everything else waits at the
  laptop. The attempt cap and the daily limit above still apply. Not built, because no feature asks for an okay yet:
  each feature that does will say what its deadline is.
- The owner has to install the ntfy app and give Ahmad the topic name (never in the repo).

## Success criteria (when built)
1. Claude's process still has no tools and no key in its environment, with the same test as today.
2. Every action is a gate kind: an unknown kind is refused, and every decision is in the audit log.
3. Spending, and any kind the owner told Ahmad to ask about, is not done until a verified "yes", and an unverified
   or late "yes" does
   nothing.
4. The kill switch halts a running action within 100 ms with every brain hanging: nothing new starts and held input
   is released. An action already issued to a program cannot be recalled, so it is named to the owner.
5. A phone reply can only tighten: "no", "stop" and "tell me more" work, and nothing in a phone reply approves or
   loosens anything, with or without a code, unless the owner has chosen the authenticated-channel option above.
   With that option, a reply approves only the one open question: a wrong, reused, late or other-question code
   changes nothing. "Stop" is the exception: it halts Ahmad and any running action even with no code and no open
   question, and resuming needs the owner at the laptop.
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
- The wake word and the speaker check, which would let spoken turns count as verified away from the keyboard.
- Running on a second machine.
