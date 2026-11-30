# Spec: core — V1

Status: implemented (Phase 1 walking skeleton). Module map: `spec/phase1-capability-map.md`.
Commands, layout, code style and secrets rules are inherited from `spec/SPEC-phase0.md`.

## Objective
Give every later module one place for config, one append-only record of what Ahmad did, one database, and
one halt switch. Nothing here talks to a brain, a mic or the network.

## Behaviour
- **Paths.** `AHMAD_HOME` (default `~/.ahmad`) holds `ahmad.env`, `ahmad.db` and `autonomy.yaml`.
  `AHMAD_WORK` (default `/srv/ahmad-work`) is the work folder. Tests point both at temp dirs.
- **Config.** pydantic-settings reads the process environment, which systemd fills from `ahmad.env`. Commands run
  outside the service, such as `ahmad doctor`, also read `~/.ahmad/ahmad.env` directly; the environment wins.
  Keys are `SecretStr` and never appear in `repr`, logs or the audit log.
- **Store.** One SQLite file in WAL mode, opened through one helper. The helper creates it as mode 600, and does the
  same for its `-wal` and `-shm` files. The schema version lives in `PRAGMA user_version`, and migrations run in
  order at open, inside a transaction. Stdlib `sqlite3` only.
- **Audit log.** The `audit` table records time (UTC), actor (`owner`, `core`, `claude`, `nim`, `local`,
  `ahmadctl`), action kind, level, decision and JSON detail. SQLite triggers abort any `UPDATE` or `DELETE` on it.
  That guards against bugs, not against someone with the `ahmad` user's shell; Claude has no tools in Phase 1.
- **Halt state.** A persisted flag. Setting it cancels every task in core's task registry and makes the gate refuse
  all actions. It survives a restart, so a crash never quietly resumes work. Only an explicit, verified resume
  clears it.
- **Reminders.** A table of due time (UTC), text, and delivered or cancelled times.
- **Approvals and undo** (schema v2). Tables for queued Level 3 actions and for undo entries; see `SPEC-policy.md`.
- **Recap, on demand.** "What did you do today" counts today's audit rows in code (questions, searches, reminders
  set and said, requests turned down for an unverified speaker) and the approvals waiting. No brain sees the log.
- **`ahmad hear "<transcript>"`.** A developer harness. It feeds one transcript through the same path the socket
  uses and prints what Ahmad would say. It is for tests and PR evidence, not a text interface for the owner.

## Success criteria (all tested)
1. An `UPDATE` or `DELETE` on `audit` raises, and the row is unchanged.
2. A secret set in the settings never shows up in `repr(settings)`, in a model dump, or in any audit row.
3. Opening a v0 or v1 database migrates it to the current version, keeping its rows. Opening it again changes
   nothing.
4. With halt set, a running request stuck in a hanging brain is cancelled within 100 ms. The flag is still set after
   reopening the store.
5. `ahmad doctor` has a `store` check: the DB opens, it is at the current schema version, and it is mode 600.
   A `notes` check says whether core can write to `notes/` in the work folder.

## Boundaries
- Always: UTC timestamps in storage; one DB helper; secrets as `SecretStr`.
- Ask first: any new dependency.
- Never: write secrets to the DB or the audit log; give the audit table an update path.

## Out of scope (deferred)
- The recap at a set evening time, unprompted: Phase 4.
