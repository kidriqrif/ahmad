# Spec: Ahmad Phase 0 (setup) — V2

Status: implemented on `agent-staging` (restart of V1, which is kept locally as tag `attempt1`)

## Objective
Give Ahmad a safe base to build on: system packages, a loopback-only Ollama, a loopback-only SearXNG,
an unprivileged `ahmad` Linux user with linger, a shared work folder, a way to move secrets in, a
deploy path, and an `ahmad doctor` that says what is broken. The full product spec is the approved
build plan. This file covers only Phase 0.

V2 exists because V1 shipped with review findings it had not fixed. Every one of them is a success
criterion below.

## Commands
```
Dev env:   uv sync --python 3.12
Test:      uv run pytest -q
Lint:      uv run ruff check . && uv tool run --from shellcheck-py shellcheck ops/ahmad-root-setup.sh
Secrets:   gitleaks detect --redact --no-banner
Root step: sudo /usr/local/sbin/ahmad-root-setup.sh <step>   # after the owner installs the reviewed script
```

## Project structure
```
ahmad/            Python package (cli, ctl, core/doctor). Phase 1+ adds brains, policy, voice, ...
ops/              root setup script, env template, systemd user unit
tests/            pytest, including tests that run the root script's embedded Python
spec/  docs/      this spec, model research
```

## Boundaries
- Always: root steps are fixed verbs with no path or command arguments; root never operates on a path
  inside a tree a non-root user can write; every step is safe to re-run on the current machine.
- Ask first: anything needing sudo (the owner installs the script), pushing, opening PRs.
- Never: commit secrets or the private brief; give `ahmad` sudo, the docker group, or read access to
  the owner's home; shred a secrets file whose import did not fully succeed.

## Success criteria
Each maps to a V1 finding (CR = CodeRabbit on PR #1, RV = the interrupted review session).

1. `ahmad doctor` marks an HTTP 4xx as broken, not healthy. (CR doctor.py:38)
2. The `ollama` step restarts the service after writing the unit, then fails unless every listener on
   11434 is loopback. (CR :92)
3. The SearXNG health wait is bounded: each request has a timeout and the loop has a deadline. (CR :149)
4. The `user` step refuses an existing `ahmad` account that has extra groups or sudo rights. (CR :161)
5. Root sets ACLs only on `/srv/ahmad-work` itself, a direct child of root-owned `/srv`. Subfolders are
   created by `ahmad`, so they inherit the default ACL. On first runs and re-runs alike, root never
   touches a path a user could swap for a symlink. (CR :180, critical)
6. The owner's home gets an explicit `user:ahmad:---` ACL entry. Removing the entry is not enough. (CR :185)
7. `deploy` builds each release in its own directory and switches `~ahmad/app` only after `uv sync`
   succeeds. The previous release stays in place. (CR :219)
8. `svc start|stop|restart|enable|disable` propagate failures. Only `status` tolerates an inactive unit. (CR :237)
9. The Phase 0 stub exits 78, and the unit sets `RestartPreventExitStatus=78`, so a config error or the
   stub does not restart-loop. (CR service:11)
10. `import-env` rejects any line it cannot parse and leaves both files untouched. It accepts
    `export KEY=v` and `KEY = v`, and shreds the staging file only after a successful write. (RV)
11. SearXNG uses the upstream container layout: no `cap_drop: ALL` (the image runs as root and needs
    its default caps), a root-owned read-only settings file, a cache volume, and an image pinned by digest.
    (V1 container never started)

## Testing strategy
pytest for the doctor checks, and for the import-env parser, run straight from the script text so the
tested code is the shipped code. shellcheck for the root script. Root-only behaviour (ACLs, users,
systemd) is verified on the machine after the owner installs the script. That evidence goes in the PR.

## Out of scope (deferred)
- Brains, policy, voice and everything else: Phase 1 and later.
- `install.sh` wrapper and the full README: Phase 8. The README covers the Phase 0 manual steps only.
- ACL/AEC step for PipeWire echo cancel: Phase 1, where the audio frontend exists.
