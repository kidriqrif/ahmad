# Spec: policy — V1

Status: gate and levels implemented (Phase 1 walking skeleton); approvals, learning and undo are next.
Module map: `spec/phase1-capability-map.md`. Depends on `core`.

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
| `read.*` (files, email, calendar, web, notifications) | 1 | |
| `organise.*` (newsletters and spam, the work folder, notes and to-dos, reminders) | 1 | |
| `self.reminder`, `self.note`, `self.calendar` | 1 | Only the owner involved |
| `draft` (prepared, not sent) | 1 | |
| `shell.safe`, `venv.install` | 1 | |
| `message.owner` | 1 | Notifications, reminders, check-ins |
| `reply.routine` | 2 | Only to an approved contact with an approved template; otherwise 3 |
| `calendar.accept` | 2 | Only from a trusted sender while the owner is free; otherwise 3 |
| `file.write_outside_work` | 2 | Backup first, always |
| `message.contact` (anything not routine) | 3 | |
| `call.*`, `text.*` to anyone but the owner | 3 | |
| `contact.new`, `money.*`, `delete.irreversible`, `system.*` | 3, floored | `system.*` covers sudo, system changes and new services |
| `skill.install`, `share.personal_data`, `post.public` | 3, floored | |
| anything else | 3 | |

- **Level.** Start from the base level, or the owner's rule for that kind if there is one. Then take the maximum with
  the level a model suggested (a model can only raise a level), and apply the raises:
  - a Level 1 action over 200 items is Level 2;
  - an outbound or sharing action with `untrusted` provenance is Level 3;
  - with autonomy paused, everything is Level 3.
- **Floors** are a constant in code. No rule and no model can take a floored kind below Level 3.
- **Rules.** `autonomy.yaml` holds plain-language rules: the owner's words, the kind (or `prefix.*`), and the level.
  A missing file means defaults. A malformed file means every action is Level 3 until it is fixed, and
  `ahmad doctor` reports it.
- **Level 3 in the skeleton.** There is no approval queue yet, so a Level 3 action is refused and Ahmad says it
  needs the owner's okay and that he can't ask for approvals yet.
- **Every decision is audited**, including refusals.

## Success criteria (implemented and tested)
1. A table test checks every row above, including the conditions on `reply.routine` and `calendar.accept`, and each
   floor against owner rules and model suggestions.
2. Injection cases never run: an email asking Ahmad to send a contact's address; a web page telling it to install
   a skill; a file telling it to delete the backups; a model suggesting Level 1 for `money.*`.
3. Mislabelling gains nothing: a Level 3 request labelled `read.web` runs only the `read.web` handler.
4. Paused autonomy makes a Level 1 action Level 3. Resuming restores the previous levels.
5. A malformed `autonomy.yaml` makes everything Level 3. It never falls back to permissive defaults.

## Next (deferred from the skeleton)
- **Approval queue.** A Level 3 item stores the action, why, what happens if it's ignored, and an expiry. Expiry is
  safe: nothing happens, and it is audited. An approval runs the kind's handler. Pending items come back in one
  batch for a spoken round-up.
- **Learning.** After 3 approvals of the same kind, an offer to lower it is queued for the owner. Nothing changes
  unless the owner says yes. Floored kinds are never offered.
- **Undo journal.** A Level 2 action keeps an undo entry for 24 hours. "Undo that" reverses the newest live one, and
  says so when there is nothing left to undo.
- **`ahmadctl request <kind> ...`** submits an action to the gate, as Claude's shell will in later phases. Its
  provenance is always `untrusted`. Exit codes: 0 ran, 75 queued (prints the id), 77 refused, 69 no handler,
  64 bad usage.

## Boundaries
- Always: the gate is the only path that runs a handler; floors and the kind table live in code.
- Ask first: any change to the kind table, the floors or the untrusted-provenance rule.
- Never: let a model or a rule lower a floored kind; let an expired or rejected item run.

## Out of scope (deferred)
- Speaker check and passphrase for approvals: Phase 2.
- Quiet-hours timing of the round-up: Phase 4.
- Real handlers for acting on the owner's behalf, and their undo: each comes with its skill (Phases 3 to 6).
  `read.web` handlers must not leak data through URLs; that's covered in Phase 5.
