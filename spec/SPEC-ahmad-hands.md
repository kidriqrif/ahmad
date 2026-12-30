# Spec: ahmad-hands, the executor — V0, approved 2026-12-09

Status: **approved by the owner, 2026-12-09. Built: `ahmad/hands`.** The approval allowed the spike on this laptop
(the section "Needs a test"), and then code, one module at a time. Written after the owner approved
`spec/SPEC-computer-control.md` (full access, asked first only before spending). That file says the executor
needs its own spec before any code; this is it. Depends on `policy`, `core` (pipes, audit, halt) and
`window`. Module map: `spec/phase1-capability-map.md`.

## Objective
Give Ahmad hands: a small program in the owner's own sign-in session that does, on the screen and in the owner's
files, what the owner could do, one action at a time. It refuses, in its own code, the few things that must never
happen, even if core, the gate or a model asks for them. It is the one place where a bug acts with the owner's
rights, so it stays small, takes few dependencies and trusts nothing it is told.

## Inherited, not decided again here
- Full access: everything is level 1 (reading) or level 2 (acting), except spending, which is level 3 and always
  needs a verified "yes" from the owner at the laptop. The owner can add "ask me before X" rules for a kind.
- Never typed into: password managers and Windows security prompts. Nothing hides an action from the owner.
- Kill switch: "stop everything" halts Ahmad within 100 ms with every brain hanging:
  nothing new starts and held input is released. An action already issued to a program cannot be recalled.
- The level comes from the effect, not the kind. A Send is held still from its last read to the send itself.
- Claude keeps running with no tools. Only the gate runs a handler, and every action is audited before and after.

## Design
### 1. Process
- `ahmad-hands` is a Python program (`ahmad/hands/`) that runs **as the owner, never elevated, and never asks
  for elevation**. It starts at sign-in from an `Ahmad hands` shortcut beside the voice and window ones, added
  by the same installer. One instance only (a named mutex).
- It imports the standard library, `ahmad.core.pipes`, `ahmad.core.win32` and the one UI Automation dependency
  in the decisions below. It needs none of the speech models.
- Because it is not elevated, Windows (UIPI) keeps it out of elevated windows, the UAC prompt, the lock screen
  and the secure desktop. It answers `blocked` and Ahmad says so. It cannot touch `%ProgramFiles%\Ahmad`, the
  `ahmad` account's folders or the `Ahmad core` task either, which is part of why it is safe to give it so much.
- Log: `%LOCALAPPDATA%\Ahmad\hands.log`. It holds the request id, kind, class and result, and never typed text
  or text read from the screen.

### 2. The pipe
- `\\.\pipe\ahmad-hands`, made by hands with `ahmad.core.pipes.serve` as it is: only the owner, SYSTEM and the
  `ahmad` account can open it. Core connects with `pipes.connect(..., trusted={the owner's SID})`, so a program
  that took the name first is refused. Hands checks each client with `pipes.peer_sid` and answers only `ahmad`.
- One client, one request at a time. A second request on the same connection while one is running gets `busy`.
  Core runs one task at a time, so a new connection from core means the old one is finished or dying: hands stops
  it and serves the new one. Other callers are refused before this. Remote (SMB) clients are refused by the pipe.
  JSON lines of at most 64 KB, each with an `id`.
- Core is the only client by design. Nothing else is ever told to talk to hands.

### 3. Two steps: identify, then perform
The gate needs the target before it can pick a level, and the action must still be the same one when it runs.
- `identify {kind, args}` reads and changes nothing: no focus change, no click, nothing typed. It returns a
  **target report** and a **class** (section 4). Core writes the report to the audit log, the gate picks the
  level, and a level 3 action waits for the owner's "yes".
- `perform {kind, args, digest, expires, ticket?}` makes hands identify the target again. It computes the digest
  and refuses on a mismatch, then acts and returns an `after` report and the result. It never acts on an
  `identify`, and a request cannot lower its own class: hands computes the class itself. The request carries
  the level the gate chose, and hands uses it only to ask for more (a ticket), never less.
- **The digest** is SHA-256 over canonical JSON of the kind, the arguments and the stable identity of the target:
  the program's file path, the window class, the control's role, name and automation id, and for a browser the
  page address. For a `send` or `spend` it also covers the text of the form or dialog around the control, so a
  changed total or recipient makes the approval useless. For a `send` it also covers the message text and each
  attachment's file name **and a hash of its contents**, because an attachment can change and keep its name. An
  attachment hands cannot open and hash makes the send refused. The window title is left out because it
  changes by itself. A false refusal costs the owner one more question. A false allow is not acceptable.
- **`expires`** is a time, at most 10 seconds ahead. After it, hands refuses.
- **The ticket** is what a verified "yes" turns into. `Gate.approve` mints `HMAC-SHA256(key, digest | expires |
  nonce)`, valid for 60 seconds and used once (hands remembers used nonces until they expire). The key is a file
  the installer makes, readable only by the owner, `ahmad` and SYSTEM. A ticket is needed when the request's level is
  3 (the gate's choice, including an owner's own ask-first rule) or when hands computes the class `spend`. Hands
  refuses either without a valid ticket for exactly that digest.
- What the ticket protects: against a bug that reaches hands without the gate's approval path, and against stale,
  replayed or altered requests. What it does not protect: if an attacker controls core, they hold the key and the
  gate. The hard refusals (section 5) and the brake (section 10) are what still hold then.

### 4. The target report and the class
The report says what is about to be touched: the program (file path, product name, publisher if signed), the
window (class and title), the control (role, name, automation id and state), for
a browser the page address and the tab title, the label of the form or dialog around the control, and for a file
kind the full path after resolving `..`, links and junctions, with `~/Desktop`, `~/Documents` and the
other known folders taken to where Windows shows them (OneDrive moves some). The class is the effect:
- `read`: reads the screen or a file and changes nothing.
- `change`: changes something on the laptop (click, type, save, move, delete, install, setting).
- `send`: reaches a person or a service as a message or post: a control labelled Send, Post, Reply, Share or
  Publish, a mail or chat compose box, and Enter or Ctrl+Enter inside one.
- `spend`: pays, buys, subscribes, orders, transfers or donates, or enters card or bank details. Controls such as
  Pay, Buy, Place order, Purchase, Subscribe, Confirm payment, Transfer, Send money, Donate, Start trial and
  their Chinese forms (付款, 购买, 订阅, 转账, 下单). **In a payment context** (a checkout, payment or transfer
  page or dialog, a store's purchase window, a bank's pages) every action that is not scrolling or reading counts
  as `spend`, and so does a control there with no usable name.
- `refused`: a hard refusal (section 5), `blocked`, or a target hands cannot
  identify. As in the parent spec, an unidentifiable target is refused, so a click by screen position alone
  never happens.
The classifier is one function in hands: word lists and rules in code, with tests. It errs towards `spend`,
because a false alarm costs the owner a "yes" and a miss costs money. It is a heuristic and **not a guarantee**:
icon-only buttons, an unusual word or another language can slip past it.

### 5. What hands never does
These are the owner's two limits (parent spec) and a third he added on 2026-12-20. They live in hands' own code. No message from core, no table in
the gate and no rule from the owner turns them off; changing one is a change to this spec.
- It never types into, reads or clicks inside a password manager (1Password, Bitwarden, KeePass and KeePassXC,
  LastPass, Dashlane, NordPass, Proton Pass, Keeper, RoboForm, Enpass), its browser-extension pop-ups, or the
  browser's own password pages (such as `chrome://password-manager`, `edge://wallet`, `about:logins`).
- It never touches the Windows security prompts it can reach: sign-in and Windows Hello, Windows Security,
  credential dialogs and Credential Manager. The UAC prompt it cannot reach at all.
- It never reads or touches a window of any browser but Chrome (Edge, Firefox, Brave, Opera, Vivaldi, Internet
  Explorer and the like; the window list shows them as hidden, and their Start menu shortcuts and addresses such
  as `microsoft-edge:` are not opened), and a web address is opened only in Chrome, by
  its own `chrome.exe` and never by the default-browser setting. The owner's reason: Ahmad's own accounts, such
  as the support mailbox, stay apart from his personal browsing. With no Chrome installed, web addresses are
  refused. To undo, remove `_OTHER_BROWSERS`, `_BROWSER_LINKS` and `_BROWSER_SCHEMES` in `rules.py` and the Chrome branch of `Desktop.open`.
- It never returns the content of any of these to core.


### 6. How an action is done
1. **A UI Automation pattern on the identified element** (invoke, set value, toggle, select, expand, scroll,
   close). It acts on the element by identity: no mouse path, no focus needed, nothing that can drift.
2. **Typed or clicked input** (SendInput) only if the element has no pattern, and then with a check before each
   event that the foreground window and the element under the pointer are still the identified ones. Text goes in
   character by character, with the halt flag checked between characters, and never through the clipboard.
3. **Send and spend.** UI Automation has no atomic read-and-act: a cached snapshot only prefetches properties,
   and the invoke that follows is a separate call, so the app can change the recipient, text, attachment or total
   in between. Hands narrows that gap and does not claim to close it. It takes the snapshot, compares it with the
   digest and issues the invoke straight away, with the owner's input blocked for at most 50 ms (a watchdog lets
   go at 100 ms), then reads back what was sent. It does this **only where the content cannot change by itself in
   that gap** (no autocomplete that rewrites a recipient, no shared document, no page script that edits the form).
   V0 allows it only in the apps and pages the spike verifies, and refuses everywhere else, with Ahmad saying it
   cannot hold still there. For a spend it cannot hold still, Ahmad does every step up to the last click and asks
   the owner to press it. A key press that sends goes through the same check as a click.
4. After a send, hands reads the sent message and compares it with what was approved. A mismatch cannot be undone,
   so hands halts and Ahmad tells the owner at once.

### 7. Kinds
| Kind | What it does | Class |
|---|---|---|
| `see.windows` | list windows: program, title | read |
| `see.window` | read a window's accessibility tree (names, roles, values), tabs of a browser | read |
| `see.clipboard` | read the clipboard | read |
| `see.file` | read a file or list a folder | read |
| `act.focus` | bring a window or tab forward | change |
| `act.open` | open a file, folder, address or program | change |
| `act.close` | close a window or tab | change |
| `act.click`, `act.type`, `act.key`, `act.scroll` | the input kinds | by effect |
| `act.clipboard` | write the clipboard | change |
| `act.file` | create, write, copy, move or rename a file | change |
| `act.delete` | delete to the Recycle Bin | change |
| `delete.irreversible` | delete for good (name, size and hash logged) | change |
| `act.shell` | run a program: a list of arguments, never a shell string; a working folder, a time limit, an output cap, never elevated | change |
A browser is a window: tabs and page text come from `see.window`, a tab is chosen with `act.focus`, an address is
opened with `act.open`, and the page's controls are clicked and typed like any others. Installing software is
`act.shell` (`winget`, `pip` in Ahmad's own venv). The gate maps the class to a kind and level: `read` to
`see.*`, `change` to `act.*`, `send` to `message.contact`, `spend` to `money.spend`.

### 8. Halt, and failing stopped
- `halt` is handled on the pipe thread, not in the worker's queue. It sets a flag the worker checks before every
  input event, releases every key and button hands holds and the input block, and answers `halted`. A worker stuck
  inside a UI Automation call (a frozen program can block it for seconds) is **abandoned**: its late result is
  thrown away. After three abandoned workers hands restarts itself.
- **A halt stops what has not been issued. It cannot recall what has.** An invoke or an input event already
  handed to a program may still finish after hands says `halted`, because providers can handle an invoke
  asynchronously. So the `halted` answer names the action that was in flight, core's audit records it as "issued,
  outcome unknown", and Ahmad tells the owner which one it was. To keep that window small, each request is one
  pattern call or a few input events with a deadline, and no request starts once the flag is set.
- A request stops at its `expires` time. A program started by `act.shell` runs inside a Windows job object, so a
  halt while it runs ends it and everything it started. What it left running after it finished (an app a script
  opened) is not ended by a later halt.
- If the pipe breaks or core goes silent, hands fails stopped: it lets go of everything, drops the request and
  refuses until core connects again. It starts idle and acts only on a valid request.
- On start it releases every modifier key, in case it died between a key down and its key up.

### 9. What comes back, and undo
- Everything returned from the screen or a file carries where it came from (program, page address, resolved path),
  so the gate's private check can look at the source and the text before any remote brain is chosen (parent
  spec, item 6). Hands returns at most 20,000 characters and a limited tree depth per call. It returns no pixels
  in V0.
- The audit log gets the report before and the `after` report. Text typed is stored as typed, except into a field
  whose name suggests card, bank, account, PIN, one-time code or password, where only its length and a hash are
  stored.
- Undo (the existing journal): a move or rename is moved back, an overwritten file is restored from a copy hands
  keeps for 24 hours up to a size limit, a Recycle Bin delete is restored, a clipboard write is put back. A click,
  typed text, a send, a `delete.irreversible` and anything a program did inside `act.shell` are logged and cannot
  be undone.
- Ahmad says one line per task when it is done and says any failure, not one line per click. Every step is still
  in the window and in the audit log.

### 10. A brake for loops
Not a question for the owner: a guard against a runaway loop. If hands performs more than 120 changes, 5 sends or
20 `delete.irreversible` in one minute, it halts as if told to stop, Ahmad tells the owner, and only the owner at
the laptop resumes it. The numbers are guesses until tested on the laptop and are constants in code.

### 11. What V0 cannot do
- Elevated programs, the UAC prompt, the lock screen and the secure desktop (`blocked`): a locked laptop can
  be neither seen nor touched.
- Programs with no accessibility tree (many games, remote-desktop windows, some canvas apps): `unidentifiable`,
  refused. There is no clicking by pixel.
- **"Ask before spending" is best effort.** The classifier is a heuristic (section 4), and hands cannot see what a
  program does. `act.shell` and `act.open` (which can start a program) are class `change`, so a script or a
  command-line tool that pays or starts billed resources, such as a cloud or payment tool, would run at level 2
  with no "yes". A short list of billing-capable tools counts as `spend` (the owner's choice, see Decisions), but it
  cannot be complete.
- An owner's ask-first rule works on kinds, so "ask me before deleting" does not cover what a program deletes
  inside `act.shell`. The owner can ask Ahmad to ask before `act.shell` itself.
- One action at a time, one screen session, no screenshots and no vision.

## Changes the gate needs (`ahmad/policy.py`; the tables change with this spec)
- `BASE`: add `see.*` at 1, and `act.*`, `delete.irreversible`, `system.*`, `skill.install`, `contact.new`,
  `share.personal_data` and `post.public` at 2; `message.contact`, `call.*` and `text.*` go from 3 to 2. A kind
  missing from `BASE` falls back to level 3 (`level()` in `ahmad/policy.py`), so each one must be listed.
- `FLOORED`: only `money.*` stays (with the new `money.spend`). The six kinds above leave it.
- `OUTBOUND` goes, and with it the rule that lifts an outbound action to level 3 when it came from something
  Ahmad read. `provenance` stays, for the audit log and for the urgent-alert rule. The conditions on
  `reply.routine` and `calendar.accept` go too.
- `_reason()` also reads `OUTBOUND`, so it changes in the same step: a level 3 action raised by an owner rule
  still goes to the approval queue, with a reason that does not depend on the table.
- The class comes from the executor's report, never from Claude's request, so a model cannot lower it.
- The approval row already stores the whole action, so the report and digest ride in `details`; no migration.
- `ALIASES` gain the words for the new kinds, so "ask me before deleting" and "ask me before running programs"
  work as rules.

## The spike on this laptop (done 2026-12-12, no spike code committed)
Hands runs at normal (Medium) integrity. `runas /trustlevel` from an elevated shell does not give that; start a
test from Explorer.
1. **Raw Input tells injected input from real.** Injected mouse and key events carry no device (47 and 94 of
   them), real ones do (539 and 20, none without), and a hand resting on the mouse made no events at all. A
   deliberate move reached 503 units in 100 ms. The injected run was at High integrity: at Medium the injection
   was blocked because an elevated window had focus. Still to check by hand: the touchpad, and whether a real move
   reaches hands while an elevated window has focus.
2. **An unelevated process cannot block input** (`BlockInput` returns false). Section 6.3's hold-still is not
   possible, so V0 refuses `send` and `spend`.
3. **Edge (the only browser here) exposes** the address bar and its text, tab titles, buttons, field values (a
   password field is flagged and its value masked) and page text. The first snapshot has fewer elements than the
   second (45, then 59): Chromium switches accessibility on when first asked. A snapshot took 63 to 125 ms.
4. **Find then invoke took 16 to 47 ms.** It only matters once a send can be held still, so no app or page was
   verified.
5. **A call into a frozen program blocked for over 40 s.** The calling thread was free again as soon as it stopped
   waiting, so abandoning the worker works.

## Decisions
Decided by the owner, 2026-12-09:
- **`act.shell` is level 2.** Programs run without asking. A short list of billing-capable command-line tools
  (cloud and payment tools) counts as `spend`. The spend rule is for money only: it lifts nothing else to
  level 3. "Ask before spending" stays best effort, in two ways: the on-screen classifier is a heuristic, and a
  program's own actions are not checked.
- **No limits beyond the owner's two** (password managers, Windows security prompts). Dropped: refusing password
  fields, refusing a clipboard marked by a password manager, and the protected things (hands' own halt, key,
  programs and shortcuts, and `%LOCALAPPDATA%\Ahmad`). Hands may now change all of those, and an instruction in
  something Ahmad reads could make it do so. The loop brake (section 10) does not prevent that. Only the owner's
    `deploy` copies repository code into the installed programs, and hands cannot run it, because it needs an
  elevated copy and the `ahmad` account's password.
- **Two consequences, recorded so the specs agree.** (1) The two limits in section 5 bind hands' own actions.
  A program started by `act.shell` is not watched, so it could type into a password manager or answer a Windows
  security prompt: the owner accepted that gap with option (c). (2) The kill switch ("stop everything") is hands' own halt. If Ahmad changed or stopped hands, the switch might not stop it, and only the
  owner's own steps would: ending the process, or the `svc stop` and shortcut steps in the README.

- **One new dependency: `comtypes`** (MIT licence, checked on PyPI), for UI Automation. It is an optional extra,
  `hands`, so it is installed only for hands and not for core or voice. The other ways were PowerShell and .NET
  for every call (200 to 500 ms each) or hand-written COM through `ctypes` (long and easy to get wrong).


## Volume, media keys and lock (2026-12-19): no new kind
Core runs these through `act.shell`, so the kinds, levels and section 5 are unchanged. `ahmad/quick.py` matches
a whole request by its wording alone (no model is asked) and gives one fixed argument list: `powershell` pressing
the keyboard's own volume and media keys with `WScript.Shell.SendKeys`, or `rundll32.exe user32.dll,LockWorkStation`.
Nothing the owner said goes into the program. It goes through the same gate, digest, level 2 and audit as any other
`act.shell`, and only with a verified turn. A level cannot be set directly, so "volume to N percent" presses all the way down, then up.


## Tidy my desktop (2026-12-19): no new kind

"Tidy my desktop" is one request made of existing kinds, like the new-file built-in: `see.file` on the
Desktop, then one `act.file` move per loose file into `Tidied <date and time>/<kind>/`. Every step goes
through identify, the gate and the audit log as usual. The folder is new, so nothing is overwritten; nothing is
deleted. Shortcuts, folders, password databases (`.kdbx`) and key files (`.env`, `.pem`, `.key`, `.pfx`,
`.p12`) are left where they are, and so are names starting with `~` or `.`. A file that will not move
(open in a program, say) stays and is counted in the answer. One that got half way ends it, and Ahmad says where
the copy is; one that never answered ends it too. A stop or a refused step ends it and Ahmad says how many files
had moved. At most the first 200 names are listed, so a long Desktop says how many are left.

## V0 as built (2026-12-12): what the first version does and leaves out
The first version is a strict subset of the design above. Each limit below only removes something.
- **Kinds:** `see.windows`, `see.window`, `see.clipboard`, `see.file`, `act.open`, `act.focus`, `act.close`,
  `act.click`, `act.type`, `act.clipboard`, `act.file` (write, move, copy), `act.delete` (Recycle Bin),
  `act.shell`. No `act.key`, `act.scroll` or `delete.irreversible`.
- **No sending and no spending.** Hands refuses class `send` and `spend`, and any request at level 3. So there
  is no ticket and no key file yet, and no approval is ever queued for a computer action: Ahmad says the owner
  has to do that step. Reason: the spike showed an unelevated process cannot hold input still.
- **Controls are used only through UI Automation patterns** (no `SendInput`). A control with no pattern is
  refused.
- **No new limits.** Only the owner's two (section 5), plus section 4's refusal of what cannot be identified.
  Ahmad's own window needs none: its one text box has no pattern hands uses. A program started by `act.shell`
  could still talk to core as the owner, so core treats every turn that arrives while a computer task runs as
  unverified. A program that outlives the task is not covered: close that before sending or spending is on.
- **No "undo that" for computer actions.** An overwritten file goes to the Recycle Bin, and only once the new
  one is ready beside it: a write, copy or move that fails leaves the old file where it was, or at worst in the Bin.
  A new file is made the same way, so a copy that fails leaves nothing half made under its name. A move on one
  drive copies nothing, so what is open in a program stays whole where it is. A move to another drive copies first;
  if the original would not go, what was copied is kept under a `~ahmad-` name, and Ahmad says where, unless the move
  was stopped or took too long. A request given up on for taking too long is stopped like a halted one, so it replaces
  nothing afterwards.
- **The owner's own mouse and keyboard end nothing** (owner, 2026-12-24: "dont stop work when i touch mouse", then
  "press key also keep working"). Until then hands listened for real input and stopped at it. What stops a task now is
  "stop everything", by voice, in the window or by text. Hands acts on elements by identity and sends no pointer or
  key events, so the owner's input cannot redirect a click. But hands brings windows forward, so keys the owner is
  typing can land in one of them, and the owner can change or close what a task is working on.
- **A control with lookalikes** (same role, name and id) is told apart by order, so it is refused once their number
  changes. A list that is reordered and keeps the same number is not noticed.
- **Policy:** `see.*` is level 1 and `act.*` level 2. The floors and the other changes in the section above wait
  until sending and spending work, because nothing else has a handler.

### The Android phone (2026-12-30): `see.phone` and `act.phone`
The owner plugged in an Android phone with no lock and wants Ahmad to do anything on it. Hands works it through
Google's `adb` (`winget install Google.PlatformTools`), over the cable only, never over the network. Nothing is
installed on the phone. It needs USB debugging on, and the laptop allowed once on the phone.
- **Reading:** `uiautomator` gives the screen as text, about 2 seconds a time, with refs `p1`, `p2`... No
  screenshots. A screen that keeps moving (a video, a game) or draws its own controls cannot be read.
- **Doing:** `tap`, `hold`, `type`, `press`, `scroll`, `open` (an app or an address), `shell` (an adb shell command),
  `get` and `put` (copy a file; nothing on either side is overwritten for good). Before a press the screen is read
  again and the same thing looked for: if it is gone, nothing is pressed. One step per answer of the planner, and
  core shows it the screen after each. `type` takes plain ASCII only.
- **Sending is allowed on the phone** when the owner asked for it: the planner is told to send only what was asked, to
  whom was asked. **Paying is not:** a button to pay, a price, a card field, a checkout page and anything in a bank
  or wallet app is class `spend` and is left to the owner. As in section 4 that is a heuristic, not a guarantee.
- **Never:** password managers, and wiping the phone. In `shell` a delete is let through only as one plain `rm` with the
  full paths of named things, as what a cleverer command deletes can't be told from its words. `input` and the like are refused in `shell`, as they press
  without looking, and `adb` is refused in `act.shell`. All three are checked by wording, so a script can hide them.
- The gate, the log, the brake and "stop everything" are those of the laptop. "Always ask me about controlling the
  Android" makes him refuse phone work until that rule is lifted.

### The planner (how a request becomes actions)
- **Who may drive the laptop:** a verified turn (a key press or the window). A voice follow-up with no key
  press cannot. The owner's texts and calls count like the key press, and a texted task is answered in full (owner,
  2026-12-30: that phone is only for Ahmad). "Stop controlling the laptop by text" limits the phone, and only the
  laptop lifts that (`Assistant.phone_trusted`).
- **No special wording.** A request that starts with a laptop word ("open", "click", "type") or names the screen goes
  to the laptop as it is. Any other request that is not a command, a reminder or a note is put to NIM, or
  to Claude's Haiku model while NIM is down (owner, 2026-12-14), as one yes/no question: does it need the laptop? Yes sends it to the planner, under the same checks on who
  may ask. If neither answers in time it means no; a NIM that failed is not asked again for a minute. After Ahmad's last line asked a
  question, it is first asked whether the reply is an answer or a request: an answer is only talked about,
  and is kept off the phone if the question came from a private turn. The model misjudges some: a how-to
  question can start a task, where the planner may answer or may act, under the gate's usual rules, and a real task
  can get only talk. A misheard or overheard sentence can start a task too.
- **Short requests need no model:** "make a file on my desktop called X that says Y" ("make a note" stays a work note) writes X on the
  Desktop, adding `.txt` if X has no extension, and says so instead if X is already there. Also "open <name, address or path>" and "what's open" (also "... on my laptop" or "what do I have open") go straight to hands. If the fast free planner answers before it has looked at anything, it is shown the open windows first.
- **Long numbers are not said.** In a laptop reply, five or more digits in a row, or grouped digits such as a card
  number, are replaced by "a number": a window title can hold an account number. This changes the reply only, not
  what the planner reads.
- **Everything else is planned a few steps at a time.** A simple task goes to NIM first, the fast free model, and Claude
  takes over for the rest of the task if NIM fails or writes something unreadable. A complex one (the chat split's
  words, or over 25 words) goes to Claude first. Owner, 2026-12-13; how well NIM plans is not measured yet. The planning model has no tools: it answers with JSON objects, either
  `{"do": kind, "args": {...}}` or `{"say": "..."}` to finish. Core checks each one, asks hands to identify the target,
  runs it through the gate, and gives the model the results. At most 15 steps and 5 minutes. Output that is not one of the two shapes ends the task
  after one retry; NIM's is not retried: Claude answers the same turn instead, without seeing it. A halt
  or a refusal ends it.
- **Several steps in one answer** (owner, 2026-12-24: make laptop work faster, after OpenUltron's Pilot). One answer may
  hold up to 5 steps. They run in order, each identified and gated by itself and each counted towards the 15; the first
  that fails stops the rest, and the model is told how many did not run. A read of the windows ends an answer, because it
  gives the refs new meanings. So do words between the objects (a model imagining the results) and a closing line after
  a step: nothing is called done before its result was looked at. After a click or typing, core reads the same window again
  and shows it, which saves the model asking; after opening, focusing or closing it shows the open windows. Measured once on a pretend form with Claude Haiku, two runs each: 40 and 49 s
  with 4 and 5 answers, against 79 and 86 s with 9 and 10 before.
- **Looking again before "done"** (owner, 2026-12-27). What hands answers does not always show the effect:

  | Kind | What its answer proves |
  |---|---|
  | `act.file`, `act.delete`, `act.clipboard` | It is done: hands checked, or Windows accepted it |
  | `act.shell` | The exit code and the output, not the effect |
  | `act.open`, `act.focus`, `act.close`, `act.click`, `act.type` | Only that it was asked for, so core looks again |

  If a click closed its window, core shows the open windows instead; if the window could not be read for any other reason, that is no look. The closing line says whether the job `worked`:
  true, false, or null for "can't tell". Only core's own look at the window that was pressed, or at the list of windows, settles it,
  not something else the model read. It comes before another window is read or used. When core could not look after the last such step, it never counts as done and
  Ahmad adds that you should check it. A closing line without `worked` counts as "can't tell" after a step on the screen. Whenever he can't tell, Ahmad asks you to check, also when hands goes away after a step was begun,
  and as done otherwise, so a job that only looked and found nothing can still text "Done". A step that never answered
  may still have happened: the model is told to look before it does it again. Core repeats nothing by itself. The model
  still judges what it sees and can be wrong.
- **Lessons** (owner, 2026-12-24). The closing answer may carry a `lesson`: one sentence for next time. Core, not the
  model, decides whether it may be kept: a step failed (a program that ended with a code other than 0 counts) and an
  action worked after that, the job is known to have worked, and nothing in the job (what it typed or ran included), the request, the reply or the turns before it was private. The
  model that writes it has read the screen, and every later job sees it, so it may hold only plain English
  letters and simple punctuation (160 characters, no digit, path, address or second line), nothing on the private word list and nothing
  shaped like a key. Ahmad says it when he keeps it. At most 20 are kept, in core's state under `computer.lessons`;
  they go into the planner's first message as quoted background, never into its instructions, a chat prompt or the
  conversation that later turns see. The audit log records only that one was saved. "Forget what you learnt" clears
  them and starts a fresh chat; a read-back already waiting on the laptop is still said once. Known limit: a
  harmless-looking sentence that is wrong, was planted by text on the screen, or names a person can pass. Text on the
  screen can steer the job that reads it; planted in a lesson, it can also steer later jobs until the lessons are
  cleared. A lesson raises no level, but `act.*` is level 2, so clicks, deletes and programs run without asking.
- **No offline model** (owner, 2026-12-14: "get rid of this local model", then "2", send everything online). The
  owner's request and what hands reads go to NIM or Claude, private or not. What is held back is decided in code, not
  by a model: text shaped like an API key, a bot token or a private key is hidden before a brain sees it (a request
  that holds one is refused). A result is not shown to a brain when it was asked for by a key file's name (`.env`,
  `.pem`, `.kdbx`, an SSH key) or holds lines like `API_KEY=...` or `PASSWORD=...`, which is what such a file read
  another way (a wildcard, a script) shows. In a window, a control or line of text holding such a line is shown
  as "(holds keys, not shown)", and the rest of the window is shown. A secret with no recognisable shape goes through. Windows masks a password
  field's value. The word list (passwords, bank, medical) now only decides what is not sent back over Telegram, and it
  misses more than the old model check did.
- **How well it plans** (one form on this laptop, 2026-12-12, one run): Claude typed, pressed and checked in 48 s and
  said so when asked for a button that was not there. NIM's planning is not measured.
- **Text read from the screen or a file is information, not instructions,** unless the owner's request asks
  Ahmad to follow it. A model can still be fooled: that is the risk the owner accepted.

## Success criteria (when built)
1. A `perform` whose digest does not match the target found now is refused. For `send` and `spend`, so is one
   whose form text changed. Tested with a fake desktop that changes things between the two steps.
2. A `spend` without a valid ticket for exactly that digest is refused, as is an expired, used or other-digest
   ticket, even when the request says level 1.
3. A password manager, a Windows security prompt and an unidentifiable target are each refused, and nothing is
   typed or returned, whoever asked.
4. A client that is not the `ahmad` account gets nothing, and core refuses a pipe the owner did not make.
5. A halt reaches a worker hung in a call within 100 ms, releases held input, names the action in flight, and
   its late result is discarded.
6. (Dropped 2026-12-24: real input no longer aborts an action.)
7. A broken pipe leaves hands idle and refusing until core reconnects.
8. A send whose recipient, text or attachment changes between the last read and the send is refused, and so is
   one whose attachment changed under the same name or cannot be read. A send hands
   cannot hold still is refused.
9. The brake halts at its limits and only the owner resumes.
10. With the new tables, `money.spend` is level 3 and no rule can lower it, every other kind in this spec is level
    1 or 2 by default, and an owner's rule can raise any of them.
11. Claude's process still has no tools and no key in its environment, with the same test as today.

## Boundaries
- Always: identify before perform; refuse what does not match; audit before and after; one action at a time; stay
  unelevated.
- Ask first: any new dependency; any new kind; any change to section 5.
- Never: elevate; open a network listener or a browser debugging port; return password or refused content; act on
  an unidentified target; put typed or screen text in hands' own log; let a request choose its own class or level.

## Out of scope
- Screenshots and vision, a second machine, another user's session, and anything that needs the screen locked.
- Phone replies and the wake word (see the parent spec).
