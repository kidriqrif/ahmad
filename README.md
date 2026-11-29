# Ahmad

Always-on, voice-first personal assistant that runs on this laptop. Work happens on `agent-staging`.
The owner reviews and merges into `main`.

Status: **Phase 0 (setup)**. See [spec/SPEC-phase0.md](spec/SPEC-phase0.md) and [docs/models.md](docs/models.md).

## Root setup (owner only)
`ops/ahmad-root-setup.sh` is the only thing that runs as root. Review the root-owned copy, never the
working tree: anything running as you can change `~/ahmad` between your review and the install.

**First install.** Until the sudoers rule exists, the installed copy still needs your password to run.
```
sudo install -o root -g root -m 755 ~/ahmad/ops/ahmad-root-setup.sh /usr/local/sbin/ahmad-root-setup.sh
less /usr/local/sbin/ahmad-root-setup.sh      # review this copy
echo 'kidriqrif ALL=(root) NOPASSWD: /usr/local/sbin/ahmad-root-setup.sh' | sudo tee /etc/sudoers.d/ahmad-setup
sudo chmod 440 /etc/sudoers.d/ahmad-setup && sudo visudo -c
```

**Update.** Stage a root-owned copy, review it, then swap it in. The rule covers only the exact path,
so the staged `.new` file can't run without your password.
```
sudo install -o root -g root -m 755 ~/ahmad/ops/ahmad-root-setup.sh /usr/local/sbin/ahmad-root-setup.sh.new
diff /usr/local/sbin/ahmad-root-setup.sh /usr/local/sbin/ahmad-root-setup.sh.new
sudo mv /usr/local/sbin/ahmad-root-setup.sh.new /usr/local/sbin/ahmad-root-setup.sh
```

**Revoke:** `sudo rm /etc/sudoers.d/ahmad-setup`.

Steps, each safe to re-run: `apt`, `ollama`, `docker`, `user`, `linger`, `import-env`, `deploy`, `svc <action>`, `doctor`.

## Manual steps
1. **Secrets:** put `KEY=value` lines in `~/.config/ahmad-staging/ahmad.env` (chmod 600). Use the keys
   from `ops/ahmad.env.example`. Then run `sudo /usr/local/sbin/ahmad-root-setup.sh import-env`. It moves
   them into `~ahmad/.ahmad/ahmad.env` and shreds the staging file. A line it can't parse stops the import,
   and both files stay as they were.
2. **Claude sign-in for the `ahmad` account:** `sudo -iu ahmad`, install Claude Code, run `claude` once to
   sign in, then `exit`.

## Development
```
uv sync --python 3.12
uv run pytest -q
uv run ruff check .
uv tool run --from shellcheck-py shellcheck ops/ahmad-root-setup.sh
```
