# Spec: Ahmad Phase 0 (setup) — V3

> **2026-12-14, owner decision:** the local (Ollama) models are removed and every brain is online. What this
> file says about a local model or the on-laptop privacy check is history. See `README.md`.

Status: implemented on `agent-staging` for Windows 11 (owner decision, 2026-12-06: Windows only). The steps that
need administrator rights or the `ahmad` account have not been verified on the machine yet.

## Objective
Give Ahmad a safe base to build on: the tools it needs, a loopback-only Ollama, a loopback-only SearXNG, a
standard Windows account called `ahmad`, a shared work folder, a way to move secrets in, a deploy path, and an
`ahmad doctor` that says what is broken. The full product spec is the approved build plan. This file covers only
Phase 0.

V2 existed because V1 shipped with review findings it had not fixed. Every one of them is still a success
criterion below, in its Windows form.

## Commands
```
Dev env:   uv sync --python 3.12
Test:      uv run pytest -q
Lint:      uv run ruff check .      # CI also runs PSScriptAnalyzer on ops/
Secrets:   gitleaks git . --redact --no-banner
Setup:     powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\ahmad-setup.ps1 <step>
           # elevated steps only from the owner's reviewed copy
```

## Project structure
```
ahmad/            Python package (cli, ctl, core/doctor). Phase 1+ adds brains, policy, voice, ...
ops/              PowerShell setup scripts, env template
tests/            pytest, including tests of the scripts in ops/
spec/  docs/      this spec, model research
```

## Boundaries
- Always: elevated steps are fixed verbs with no path or command arguments; they run only from an
  administrator-owned reviewed copy, run no git, uv or Python, and write nothing inside a folder a
  non-administrator can write, apart from the one deny entry on the owner's profile; every step is safe to re-run.
- Ask first: anything needing administrator rights (the owner runs it), pushing, opening PRs.
- Never: commit secrets or the private brief; make `ahmad` an administrator or a member of `docker-users`, or give
  it access to the owner's profile; delete a secrets file whose import did not fully succeed.

## Success criteria
1. `ahmad doctor` marks an HTTP 4xx as broken, not healthy.
2. The `ollama` step restarts Ollama after setting its listen address, then fails unless every listener on 11434
   is loopback.
3. The SearXNG health wait is bounded: each request has a timeout and the loop has a deadline.
4. The `user` step refuses an existing `ahmad` account that is in any group beyond `Users`.
5. Elevation never trusts a folder it did not make: it refuses a `%ProgramData%\Ahmad` that is a link, or that
   anyone but Windows and the administrators owns or may change, and holds the reviewed copy of the script to the
   same rule. The work folder's grants are set once, when it is created (a later run only checks them), and `ahmad`
   creates its subfolders.
6. The owner's profile gets an explicit, inherited deny entry for `ahmad`. Merely not granting it is not enough.
7. `deploy` builds each release in its own folder and switches `ahmad`'s `app` junction only after `uv sync`
   succeeds and the owner is recorded. A failed deploy or switch leaves the previous release live.
8. `svc` actions propagate failures.
9. A configuration error makes `ahmad run` exit 78, and the task restarts at most three times, a minute apart, so
   it cannot restart-loop.
10. `import-env` rejects any line it cannot parse and leaves both files untouched. It accepts `export KEY=v` and
    `KEY = v`, and deletes the staging file only after a successful write.
11. SearXNG uses the upstream container layout: no `cap_drop: ALL` (the image needs its default capabilities), a
    read-only settings file, a cache volume, an image pinned by digest, and a port published to this PC only.

## Testing strategy
pytest for the doctor checks, the import-env module and the scripts: they parse, stay ASCII (Windows PowerShell
misreads anything else without a byte order mark), the parts that protect secrets behave, and the release script
builds for real in a temporary folder. PSScriptAnalyzer in CI. Elevated behaviour (the account, folder
permissions, the scheduled task, running as `ahmad`) is verified on the machine after the owner runs the steps.
That evidence goes in the PR.

## Out of scope (deferred)
- Brains, policy, voice and everything else: Phase 1 and later.
- A one-command installer and the full README: Phase 8.
- Echo cancellation for the microphone: with the audio frontend, later.
