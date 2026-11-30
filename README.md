# Ahmad

Always-on, voice-first personal assistant that runs on this laptop. Work happens on `agent-staging`.
The owner reviews and merges into `main`.

Status: **Phase 1 walking skeleton.** Press a hotkey, ask in English, and Ahmad answers out loud: time, date,
Singapore weather, web search, reminders and timers, or a chat with Claude, NVIDIA NIM or a local model. Every
action passes one policy gate and lands in an append-only audit log. See
[spec/phase1-capability-map.md](spec/phase1-capability-map.md), [docs/models.md](docs/models.md) and
[docs/voices.md](docs/voices.md).

## Use it
- **Talk:** press <kbd>Super</kbd>+<kbd>Alt</kbd>+<kbd>A</kbd>, wait for the two-note chime, and speak. Ahmad
  answers, then listens for 8 more seconds for a follow-up. Press the hotkey while he's talking to cut him off.
- **Stop:** say "stop everything". He only hears you during a turn, so if he isn't listening, press the hotkey
  first (that also cuts him off mid-sentence). He stays stopped, even across restarts, until you press the hotkey
  and say "carry on".
- **Type instead (developer tool):** `~/.local/share/ahmad/venv/bin/ahmad-voice send "what's the weather"`.
- **Pick a brain:** add "use Claude for this", "use NIM" or "do it locally". Anything that sounds private
  (passwords, bank, medical) stays on the local model, unless you name a remote brain: then that one turn's words
  go to it (never your earlier private turns).

## Where things run
| Piece | Runs as | Unit | Logs |
|---|---|---|---|
| Core: policy, brains, skills, reminders | `ahmad` | `ahmad-core` (ahmad's user manager) | `sudo /usr/local/sbin/ahmad-root-setup.sh svc logs` |
| Voice: hotkey, mic, speech, speaker | you | `ahmad-voice` (your user manager) | `journalctl --user -u ahmad-voice -f` |

They talk only through `/run/ahmad/core.sock`. The mic is open only while you're in a turn.

**Install or update the voice frontend** (no root): `ops/install-voice.sh --start`. It builds its own venv in
`~/.local/share/ahmad/venv`, checks the Kokoro files against pinned hashes, installs the user unit and sets the
hotkey (`AHMAD_HOTKEY` to change it). **Deploy core:** commit, then `sudo /usr/local/sbin/ahmad-root-setup.sh
deploy` and `svc restart`.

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
uv sync --python 3.12 --extra voice    # without --extra voice the voice tests are skipped
uv run pytest -q
uv run ruff check .
uv tool run --from shellcheck-py shellcheck ops/*.sh
AHMAD_HOME=$(mktemp -d) uv run ahmad hear "what time is it"   # one turn in-process, no service needed
uv run ahmad-voice file in.wav -o out.wav     # one spoken turn against the running core, files instead of devices
```
