# Spec: ahmad-hands, the executor — DRAFT, V0

Status: **draft for the owner to read and change. Nothing here is built.** Written 2026-12-09, after the owner
approved `spec/SPEC-computer-control.md` (full access, asked first only before spending). That file says the
executor needs its own spec before any code; this is it. Depends on `policy`, `core` (pipes, audit, halt) and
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
- Kill switch: "stop everything", or moving the real mouse, halts Ahmad within 100 ms with every brain hanging:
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
- One client, one request at a time. A request that arrives while hands is busy gets `busy`. JSON lines of at
  most 64 KB, each with an `id`.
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
  gate. The hard refusals (section 5) and the brake (section 11) are what still hold then.

### 4. The target report and the class
The report says what is about to be touched: the program (file path, product name, publisher if signed), the
window (class and title), the control (role, name, automation id, state, and whether it is a password field), for
a browser the page address and the tab title, the label of the form or dialog around the control, and for a file
kind the full path after resolving `..`, links and junctions. The class is the effect:
- `read`: reads the screen or a file and changes nothing.
- `change`: changes something on the laptop (click, type, save, move, delete, install, setting).
- `send`: reaches a person or a service as a message or post: a control labelled Send, Post, Reply, Share or
  Publish, a mail or chat compose box, and Enter or Ctrl+Enter inside one.
- `spend`: pays, buys, subscribes, orders, transfers or donates, or enters card or bank details. Controls such as
  Pay, Buy, Place order, Purchase, Subscribe, Confirm payment, Transfer, Send money, Donate, Start trial and
  their Chinese forms (付款, 购买, 订阅, 转账, 下单). **In a payment context** (a checkout, payment or transfer
  page or dialog, a store's purchase window, a bank's pages) every action that is not scrolling or reading counts
  as `spend`, and so does a control there with no usable name.
- `refused`: a hard refusal (section 5), a protected target (section 6), `blocked`, or a target hands cannot
  identify. As in the parent spec, an unidentifiable target is refused, so a click by screen position alone
  never happens.
The classifier is one function in hands: word lists and rules in code, with tests. It errs towards `spend`,
because a false alarm costs the owner a "yes" and a miss costs money. It is a heuristic and **not a guarantee**:
icon-only buttons, an unusual word or another language can slip past it.

### 5. What hands never does
These are the owner's two limits (parent spec). They live in hands' own code. No message from core, no table in
the gate and no rule from the owner turns them off; changing one is a change to this spec.
- It never types into, reads or clicks inside a password manager (1Password, Bitwarden, KeePass and KeePassXC,
  LastPass, Dashlane, NordPass, Proton Pass, Keeper, RoboForm, Enpass), its browser-extension pop-ups, or the
  browser's own password pages (such as `chrome://password-manager`, `edge://wallet`, `about:logins`).
- It never touches the Windows security prompts it can reach: sign-in and Windows Hello, Windows Security,
  credential dialogs and Credential Manager. The UAC prompt it cannot reach at all.
- It never returns the content of either to core.
- **Extra limits I propose, not yet the owner's decision** (see Decisions, which also covers section 6): it never
  types into or reads a password field in any program, and never reads a clipboard that carries the "exclude from
  history" markers password managers set. Until the owner decides, hands treats both as on.

### 6. Protected things
"Nothing hides an action from the owner" needs a few things Ahmad cannot switch off. Hands refuses to write,
delete, rename, change the permissions of, or end the process of: its own folder and key file, the voice,
window and hands programs and their shortcuts, and `%LOCALAPPDATA%\Ahmad` (which holds their programs and
settings). The owner can still do all of it by hand.
- Ahmad **can** edit its own skills as code in the repository. Nothing goes live until the owner runs `deploy`,
  which needs an elevated copy and the `ahmad` account's password. That step stays the owner's, and it is the
  one place between Ahmad's own code and the gate's rights.
- For `act.shell` and any program Ahmad starts, this rule is **best effort**: hands checks the program and its
  arguments for protected paths and refuses the obvious ones, but it cannot see inside a script.

### 7. How an action is done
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

### 8. Kinds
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

### 9. Halt, and failing stopped
- `halt` is handled on the pipe thread, not in the worker's queue. It sets a flag the worker checks before every
  input event, releases every key and button hands holds and the input block, and answers `halted`. A worker stuck
  inside a UI Automation call (a frozen program can block it for seconds) is **abandoned**: its late result is
  thrown away. After three abandoned workers hands restarts itself.
- **A halt stops what has not been issued. It cannot recall what has.** An invoke or an input event already
  handed to a program may still finish after hands says `halted`, because providers can handle an invoke
  asynchronously. So the `halted` answer names the action that was in flight, core's audit records it as "issued,
  outcome unknown", and Ahmad tells the owner which one it was. To keep that window small, each request is one
  pattern call or a few input events with a deadline, and no request starts once the flag is set.
- **Real input aborts.** Hands listens for Raw Input from a real device while it acts. A real mouse move or key
  press halts the action and says why. Events it injects itself carry no device and are ignored. It does not use a
  low-level hook, because Windows silently removes a hook that answers too slowly, which would end the kill switch
  without a sound.
- A request stops at its `expires` time. A program started by `act.shell` runs inside a Windows job object, so a
  halt ends it and everything it started.
- If the pipe breaks or core goes silent, hands fails stopped: it lets go of everything, drops the request and
  refuses until core connects again. It starts idle and acts only on a valid request.
- On start it releases every modifier key, in case it died between a key down and its key up.

### 10. What comes back, and undo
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

### 11. A brake for loops
Not a question for the owner: a guard against a runaway loop. If hands performs more than 120 changes, 5 sends or
20 `delete.irreversible` in one minute, it halts as if told to stop, Ahmad tells the owner, and only the owner at
the laptop resumes it. The numbers are guesses until tested on the laptop and are constants in code.

### 12. What V0 cannot do
- Elevated programs, the UAC prompt, the lock screen and the secure desktop (`blocked`): a locked laptop can
  be neither seen nor touched.
- Programs with no accessibility tree (many games, remote-desktop windows, some canvas apps): `unidentifiable`,
  refused. There is no clicking by pixel.
- **"Ask before spending" is best effort.** The classifier is a heuristic (section 4), and hands cannot see what a
  program does. `act.shell` and `act.open` (which can start a program) are class `change`, so a script or a
  command-line tool that pays or starts billed resources, such as a cloud or payment tool, would run at level 2
  with no "yes". A short list of billing-capable tools counts as `spend` (see Decisions), but it cannot be
  complete.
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
- The class comes from the executor's report, never from Claude's request, so a model cannot lower it.
- The approval row already stores the whole action, so the report and digest ride in `details`; no migration.
- `ALIASES` gain the words for the new kinds, so "ask me before deleting" and "ask me before running programs"
  work as rules.

## Needs a test on this laptop before any code (a spike, no commits to the repo)
1. Does Raw Input tell injected input from real here (a null device for injected events), and what move or key
   threshold ignores a resting hand but catches a deliberate move?
2. Can an unelevated process block input for a few milliseconds, and does the watchdog release it?
3. Do Chrome, Edge and Firefox expose address, tabs, buttons and form text through UI Automation here, and what
   switches it on?
4. How long is the gap between a cached snapshot and the invoke that follows it, and in which apps and pages can
   the content change inside it? The 50 ms hold, and the list of places a send or spend is allowed, depend on it.
5. How long does a UI Automation call to a frozen program block, and does abandoning the worker free the pipe
   thread in time?

## Decisions for the owner
- **Spending and `act.shell`.** Options: (a) every `act.shell` is level 3, which is safe and means Ahmad asks
  before running any program; (b) level 2 only for a short allowlist (`winget`, `pip` in Ahmad's own venv, `git`)
  and level 3 for the rest; (c) level 2 for all, with a short list of billing-capable tools (cloud and payment
  command-line tools) counted as `spend`, and the gap stated plainly. **Recommended: (c)**, because (a) and (b)
  turn "only spending asks" into "programs ask", which is not what the owner chose. The cost is that "ask before
  spending" is best effort, in two ways: the on-screen classifier is a heuristic, and a program's own actions
  are not checked.
- **Limits I added beyond the owner's two.** (1) Never type into or read a password field in any program: Ahmad
  could still click "Sign in" after the browser fills the password itself, but could never type a password it
  read in an email. (2) Never read a clipboard marked by a password manager. (3) Section 6, protected things: hands
  cannot switch off its own halt, key, programs or shortcuts. (4) Ahmad's own skills go live only when the owner
  runs `deploy`. **Recommended: keep all four.** Each one can be dropped by editing this spec.
- **A new dependency.** UI Automation from Python needs `comtypes`, a Python package for Windows COM (check its
  licence before adding; as far as I know it is MIT). Other ways: PowerShell and .NET for every call (no
  dependency, but 200 to 500 ms each and a process per call), or hand-written COM through `ctypes` (no dependency,
  but long and easy to get wrong). **Recommended: `comtypes`**, only in hands. The parent spec says to ask first.
- **Protecting hands from `act.shell`.** Best effort in V0 (above). The stronger option is a deny rule in
  Windows on hands' folder and key file for the owner's own account. **Recommended: best effort now, revisit
  after the spike.**

## Success criteria (when built)
1. A `perform` whose digest does not match the target found now is refused. For `send` and `spend`, so is one
   whose form text changed. Tested with a fake desktop that changes things between the two steps.
2. A `spend` without a valid ticket for exactly that digest is refused, as is an expired, used or other-digest
   ticket, even when the request says level 1.
3. A password manager, a Windows security prompt, a protected path and an unidentifiable target are each
   refused, and nothing is typed or returned, whoever asked. So is a password field, if the owner keeps that
   limit.
4. A client that is not the `ahmad` account gets nothing, and core refuses a pipe the owner did not make.
5. A halt reaches a worker hung in a call within 100 ms, releases held input, names the action in flight, and
   its late result is discarded.
6. A real mouse move or key press during an action aborts it; an injected one does not (checked by hand on the
   laptop, not in CI).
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
- Ask first: any new dependency; any new kind; any change to sections 5 and 6.
- Never: elevate; open a network listener or a browser debugging port; return password or refused content; act on
  an unidentified target; put typed or screen text in hands' own log; let a request choose its own class or level.

## Out of scope for this draft
- Screenshots and vision, a second machine, another user's session, and anything that needs the screen locked.
- Phone replies and the wake word (see the parent spec).
