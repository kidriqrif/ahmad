# Spec: policy — V1

> **2026-12-14, owner decision:** the local (Ollama) models are removed and every brain is online. What this
> file says about a local model or the on-laptop privacy check is history. See `README.md`.

Status: gate, levels, approval queue, learning offers, the undo journal and `ahmadctl request` implemented
(Phase 1). Module map: `spec/phase1-capability-map.md`. Depends on `core`.

## Objective
Decide in code, never by a model's mood, whether Ahmad may do something on its own (Level 1), may do it and then
say so (Level 2), or must ask first (Level 3). Every action, from any brain or channel, passes one gate, and the gate
is also the only thing that runs actions.

## Behaviour (implemented)
- **Action.** An action has a `kind` from the table below, a target, details, an item count, and a provenance:
  `owner` if the owner asked directly, `untrusted` if derived from email, web or file text.
- **Kinds are bound to handlers.** Each kind has at most one registered handler, and only the gate runs it, after
  the decision. A caller can't hand in its own code, so mislabelling an action only gets it the mislabelled kind's
  handler. A kind with no handler is refused as "not available". The skeleton registers handlers only for its
  skills (time, weather, search, reminders).

| Kind | Base level | Notes |
|---|---|---|
| `read.*` (files, email, calendar, web, notifications) | 1 | `read.calendar`: `spec/SPEC-calendar.md` |
| `organise.*` (newsletters and spam, the work folder, notes and to-dos, reminders) | 1 | |
| `self.reminder`, `self.note`, `self.calendar` | 1 | Only the owner involved |
| `draft` (prepared, not sent) | 1 | |
| `shell.safe`, `venv.install` | 1 | |
| `message.owner` | 1 | Notifications, reminders, check-ins |
| `see.*` (look at the laptop) | 1 | `spec/SPEC-ahmad-hands.md` |
| `act.*` (work the laptop) | 2 | `spec/SPEC-ahmad-hands.md` |
| `reply.routine` | 2 | Only to an approved contact with an approved template; otherwise 3 |
| `calendar.accept` | 2 | Only from a trusted sender while the owner is free; otherwise 3 |
| `file.write_outside_work` | 2 | Backup first, always |
| `message.contact` (anything not routine) | 3 | |
| `call.*`, `text.*` to anyone but the owner | 3 | |
| `contact.new`, `money.*`, `delete.irreversible`, `system.*` | 3, floored | `system.*` covers administrator actions, system changes and new services |
| `skill.install`, `share.personal_data`, `post.public` | 3, floored | |
| anything else | 3 | |

- **Level.** Start from the base level, or the owner's rule for that kind if there is one. The conditions on
  `reply.routine` and `calendar.accept` apply after the rule, so no rule skips them. Then take the maximum with
  the level a model suggested (a model can only raise a level), and apply the raises:
  - a Level 1 action over 200 items is Level 2;
  - an outbound or sharing action with `untrusted` provenance is Level 3;
  - with autonomy paused, everything is Level 3.
- **Floors** are a constant in code. No rule and no model can take a floored kind below Level 3.
- **Rules.** `autonomy.yaml` holds plain-language rules: the owner's words, the kind (or `prefix.*`), and the level.
  Saving an "always ask" rule for a `prefix.*` drops earlier lower rules for single kinds under it.
  A missing file means defaults. A malformed file means every action is Level 3 until it is fixed, and
  `ahmad doctor` reports it.
- **Approval queue.** A Level 3 action is stored with the action, why it is Level 3 (rules file broken, autonomy
  paused, floored, untrusted request, the owner's rule, or the default) and a 12-hour expiry. Ahmad asks right
  away: what he wants to do, why he's asking, that nothing happens if it's left, and how to answer. Expiry is safe:
  nothing happens, and it is audited. An approval runs the kind's handler exactly once, and never while halted.
  Rejected and expired items never run. One for a reminder expires when the reminder is due. A reminder approved after its time has passed is not set, and Ahmad
  says so. A halt while an approved action is running closes it as cancelled, audited, so it never counts as done.
- **Learning.** After 3 approvals of one kind that was only Level 3 by default, Ahmad offers, in that same reply, to
  stop asking. Nothing changes unless the owner says yes, and counting starts again after any answer. Floored kinds,
  kinds the owner's own rule says to ask about, and approvals caused by a pause or untrusted text never count.
  Accepting sets the kind to Level 1 if its base level is 1, otherwise Level 2 (do it, then say so).
- **Rules by voice.** Rule commands (see `SPEC-intents.md`) rewrite `autonomy.yaml` atomically. A malformed file is
  never overwritten.
- **Undo journal.** An action that can be reversed stores its inverse action for 24 hours. "Undo that" sends the
  newest live inverse through the gate, like any other action. Undoable so far: setting a reminder (the inverse
  cancels that one reminder, and says so if it has already gone off), and adding or ticking off a note or to-do.
  A note's inverse names its exact line; if that line has changed, Ahmad leaves the file alone, even when an
  identical line sits elsewhere. Known limit: if the owner puts the same text on that same line by hand, undo
  treats it as Ahmad's, because plain Markdown files have nowhere to keep an ID.
- **A handler that fails** (the notes folder can't be read or written, say) says why, is audited as failed, and counts as
  not done. An undo that fails when it runs straight away stays in the journal, so "undo that" can be said again
  once the cause is fixed. (An undo queued for approval, say while autonomy is paused, leaves the journal when it
  is queued; if it then fails, it can't be retried.)
- **`ahmadctl request <kind> <words>`** submits an action to the gate, as Claude's shell will in later phases. Its
  provenance is always `untrusted`. The words are read by the same parser as a spoken request and must ask for the
  kind named, so a caller can't hand a handler fields of its own, or queue one action and describe another to the
  owner. A private-looking search is refused. So is every notes kind, adding a note included (only core writes the
  notes files), and reading out or cancelling reminders (the caller may be a remote brain, and cancelling can't be
  undone). Exit codes: 0 ran, 1 the handler failed,
  64 not understood, 69 no handler for the kind, 75 queued (prints the id), 77 refused. Known limit: core doesn't
  announce what is queued this way; the owner hears it on asking "what's waiting".
- **Every decision is audited**, including refusals, expiries and rule changes.

## Success criteria (implemented and tested)
1. A table test checks every row above, including the conditions on `reply.routine` and `calendar.accept`, and each
   floor against owner rules and model suggestions.
2. Injection cases never run: an email asking Ahmad to send a contact's address; a web page telling it to install
   a skill; a file telling it to delete the backups; a model suggesting Level 1 for `money.*`.
3. Mislabelling gains nothing: a Level 3 request labelled `read.web` runs only the `read.web` handler.
4. Paused autonomy makes a Level 1 action Level 3. Resuming restores the previous levels.
5. A malformed `autonomy.yaml` makes everything Level 3. It never falls back to permissive defaults.
6. An approval runs once; a second yes, a rejected item and an expired item run nothing. Halted, it runs nothing.
7. Learning is offered after the third default approval, never for a floored kind, and changes nothing on a no.
8. Undo cancels the reminder just set, says so when it already went off, and finds nothing after 24 hours.
9. A v1 database with rows migrates to v2 with the rows intact.
10. `ahmadctl request` marks what it submits as untrusted, runs and queues nothing it refuses, and exits with the
    codes above.

## Next
- **Spoken round-up** of waiting approvals at a quiet time (Phase 4). Until then the owner asks "what's waiting".

## Boundaries
- Always: the gate is the only path that runs a handler; floors and the kind table live in code.
- Ask first: any change to the kind table, the floors or the untrusted-provenance rule.
- Never: let a model or a rule lower a floored kind; let an expired or rejected item run.

## Out of scope (deferred)
- Speaker check and passphrase for approvals: Phase 2.
- Quiet-hours timing of the round-up: Phase 4.
- Real handlers for acting on the owner's behalf, and their undo: each comes with its skill (Phases 3 to 6).
  `read.web` handlers must not leak data through URLs; that's covered in Phase 5.
