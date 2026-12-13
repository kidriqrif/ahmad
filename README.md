# Ahmad

Always-on, voice-first personal assistant that runs on this laptop, on Windows 11. Work happens on
`agent-staging`. The owner reviews and merges into `main`.

Status: **Phase 1 walking skeleton.** Press a hotkey, ask in English, and Ahmad answers out loud: time, date,
Singapore weather, web search, reminders and timers, or a chat with Claude, NVIDIA NIM or a local model. Every
action passes one policy gate and lands in an append-only audit log. See
[spec/phase1-capability-map.md](spec/phase1-capability-map.md), [docs/models.md](docs/models.md) and
[docs/voices.md](docs/voices.md).

## Use it
- **Talk:** press <kbd>Win</kbd>+<kbd>Alt</kbd>+<kbd>A</kbd>, wait for the two-note chime, and speak. Ahmad
  answers, then listens for 8 more seconds for a follow-up. Press the hotkey while he's talking to cut him off.
- **Only your voice:** Ahmad learns it from your first six hotkey requests (say a full sentence; nothing to set
  up, and no audio is kept). From then on he answers only you: anyone else who presses the hotkey is told
  "Sorry, I only answer my owner.", and "stop" still works for anyone. In the 8-second follow-up, very short
  replies like "yes" need the hotkey. If he stops recognising you (a cold, a new microphone), type in the chat
  window, or delete `%LOCALAPPDATA%\Ahmad\voice\owner.npy` to have him learn again. It is a filter, not a
  lock: a recording of you passes, and if the check itself breaks, the hotkey answers whoever presses it.
- **This laptop:** ask "how much battery do I have", "how much RAM is free", "how much disk space is left",
  "how long has my laptop been on", "what are my laptop specs" or "how's my laptop doing". Windows answers at
  once, with no model and no internet. Deeper questions (installed programs, what is using memory) he looks up
  on the laptop. The make, processor, memory, disk size and Windows version also go with requests to whichever
  model answers.
- **Your name:** press the hotkey and say "my name is …". He reads it back, so say it again if he heard it wrong.
  He keeps it across restarts, and it goes with your requests to whichever model answers, online ones included.
  "Forget my name" removes it and starts a fresh chat.
- **About you:** press the hotkey and say "remember that I …" or "remember my …". He keeps it across restarts.
  Only the laptop's own model is ever shown it, so a question about yourself is answered on the laptop, more
  slowly and more simply. "What do you know about me" reads it back, and "forget everything about me" clears it
  and starts a fresh chat. He won't keep passwords, PINs or long numbers.
- **Stop:** say "stop everything". He only hears you during a turn, so if he isn't listening, press the hotkey
  first (that also cuts him off mid-sentence). He stays stopped, even across restarts, until you press the hotkey
  and say "carry on".
- **Type instead (developer tool):** `& "$env:LOCALAPPDATA\Ahmad\venv\Scripts\ahmad-voice.exe" send "what time is it"`.
- **Pick a brain:** add "use Claude for this", "use NIM" or "do it locally". Anything that sounds private
  (passwords, bank, medical) stays on the local model, even when you name a remote brain: Ahmad answers locally
  and says it kept the request at home (decided 2026-12-07, because a spoken request is not verified and it
  would otherwise be the one way to send private words out). As a second check, the local model reads each
  request that would otherwise go to NIM or Claude, named or not, and keeps it on the laptop if it holds private
  details. It is not a guarantee:
  it needs Ollama running (`ollama` step below); a failed, unclear or "no" answer leaves the word list's choice,
  and after a failure or a timeout the check is skipped for the next 60 seconds, so every request in that minute
  goes unread; reminders, notes and web searches never reach it; and the `ahmad_ollama_url` setting has to stay on this laptop
  (the default) for anything to stay local.

- **Work the laptop:** by voice (with the hotkey, so Ahmad is sure it is you) or in the chat window, say "open
  notepad", "open my downloads", "what's open", "what's on my screen" or "make a file on my desktop called test that
  says hello" (no model plans that one, and it never replaces a file), or ask for something longer, such as
  "click save in notepad" or "delete the old notes file". Ahmad can read windows and files, open programs, files
  and web addresses, click and type into controls, copy to the clipboard, write, copy and move files, delete to
  the Recycle Bin and run programs. Deleting and overwriting always go to the Recycle Bin first. He never
  presses a button that would send a message or pay: he stops and leaves that one to you. He stays out of
  password managers and Windows security prompts, and he never reads a password field. He cannot see or work
  windows that run as administrator, or the lock screen. Anything on screen that sounds private or is shaped like
  an API key stays on the laptop's model; a secret with no recognisable shape can still reach NVIDIA or Claude. A longer
  request is planned one step at a time, at most 15 steps and 5 minutes: a simple one by NVIDIA NIM (Claude takes over if NIM
  fails), a complex one by Claude, and a private one by the laptop's own 8B model. The laptop's model is much weaker than
  Claude here, and NIM's planning is not measured yet: watch it, and check what it did. While Ahmad works the laptop, your
  other questions are answered by the laptop's chat model, which is slower and weaker. If you touch the mouse or keyboard, he
  stops at once; keep your hands off while he works. "Stop everything" stops him too. The details are in
  [spec/SPEC-ahmad-hands.md](spec/SPEC-ahmad-hands.md).
- **Work the laptop by text:** off until you say, at the laptop, "let me control the laptop by text" (turn it off
  with "stop controlling the laptop by text"). Then a text can do the same, and Telegram only hears "Done." or "I
  couldn't do that."; what Ahmad saw stays on the laptop. Turn on Telegram's two-step verification first.

## Where things run
| Piece | Runs as | Started by | Log |
|---|---|---|---|
| Core: policy, brains, skills, reminders | `ahmad`, a standard user | the scheduled task `Ahmad core`, with Windows | the `logs` step of `ops\ahmad-setup.ps1` |
| Voice: hotkey, mic, speech, speaker | you | the `Ahmad voice` shortcut in your Startup folder | `%LOCALAPPDATA%\Ahmad\voice.log` |
| Chat window: type to Ahmad, reminders pop up | you | the `Ahmad window` shortcut in your Startup folder | `%LOCALAPPDATA%\Ahmad\window.log` |
| Hands: reads the screen and works the laptop for core | you | the `Ahmad hands` shortcut in your Startup folder | `%LOCALAPPDATA%\Ahmad\hands.log` |

They talk only through named pipes. Core answers only your account, and the voice frontend checks that core's
account made `\\.\pipe\ahmad-core` before it sends anything. Hands, which runs as you, answers only core's
account on `\\.\pipe\ahmad-hands`, and core checks that you made that pipe. Hands logs which kinds of action ran
and how they ended, never what was typed or read. The mic is open only while you're in a
turn. Notes and to-dos live in `%ProgramData%\Ahmad\work`, which you and `ahmad` share. Ollama and Docker Desktop
run in your session, so the local model and web search work once you've signed in.

## Setup
Every step is safe to run again. The commands are for Windows PowerShell. Web search needs Docker Desktop.

**1. Review the script that needs administrator rights.** Anything running as you can change your copy of the
repository, so the `deps`, `user` and `svc` steps run only from a copy that only administrators can change.
Replace `<you>` with your user folder, in an elevated PowerShell:
```powershell
$ahmad = "$env:ProgramFiles\Ahmad"
New-Item -ItemType Directory -Force $ahmad | Out-Null
Copy-Item C:\Users\<you>\ahmad\ops\ahmad-setup.ps1 $ahmad
notepad "$ahmad\ahmad-setup.ps1"      # review this copy
```

**2. Tools and the account**, in the same elevated window:
```powershell
powershell -NoProfile -ExecutionPolicy RemoteSigned -File "$ahmad\ahmad-setup.ps1" deps
powershell -NoProfile -ExecutionPolicy RemoteSigned -File "$ahmad\ahmad-setup.ps1" user
```
`deps` installs git and uv for every account. `user` asks you to choose a password for the new `ahmad` account,
creates the shared work folder, and adds an entry on your profile folder that denies `ahmad` access to it and to
what inherits its permissions. The entry does not beat a permission that something inside grants by itself (to
`Users`, for example), and it does not reach items with inheritance switched off, so check your sensitive folders
before you rely on it.

**3. Local model, search and the first release**, in a normal PowerShell, in the repository:
```powershell
powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\ahmad-setup.ps1 ollama
ollama pull llama3.2:3b                # chat, 2.0 GB; in a new window if `ollama` isn't found yet
ollama pull llama3.1:8b                # privacy check and private laptop tasks, 4.9 GB; both stay loaded, about 8.2 GB of RAM
powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\ahmad-setup.ps1 search
powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\ahmad-setup.ps1 deploy
```
The `ollama` step also puts an `Ollama` shortcut in your Startup folder, so the local model comes back after a
restart once you have signed in. `deploy` builds the committed `HEAD` as `ahmad`, so it asks for that account's password.

**4. Keys.** Put `KEY=value` lines in `%USERPROFILE%\.ahmad-staging\ahmad.env`, using the keys in
`ops/ahmad.env.example`, and save the file as UTF-8 (Notepad does; `>` in Windows PowerShell writes UTF-16, which is
refused). Then run the `import-env` step the same way. It merges them into `ahmad`'s own `ahmad.env` and deletes the
staging file. A line it can't parse stops the import, and both files stay as they were. Core reads the keys when it
starts, so if it is already running, run `svc restart` from the elevated copy.

**Phone alerts (free).** An approval marked urgent alerts your phone, and one that can wait stays on the laptop
until you ask "what's waiting". Alerts come from a Telegram bot of your own:
1. In Telegram, open @BotFather, send `/newbot`, and follow the questions. It gives you a token. Keep it secret:
   whoever holds it can speak as the bot.
2. Open your new bot and press Start, then send it one word. Telegram does not let a bot message you before that.
3. Open `https://api.telegram.org/bot<token>/getUpdates` in a browser, with your token in place of `<token>`, and
   copy the number after `"chat":{"id":`. That is your Telegram id.
4. Put both in `ahmad.env` as `TELEGRAM_BOT_TOKEN=` and `TELEGRAM_OWNER_CHAT_ID=`, then run `import-env`.

The alert is the same fixed sentence every time. If you haven't answered, it is sent again every 10 minutes, up to
12 attempts for each approval; a failed attempt counts, and time while Ahmad is halted does not, so it can alert
again after you resume. If Telegram refuses an alert (an HTTP 403 before you pressed Start, say) or the address isn't
https, that approval is not alerted again, even after you fix the setting; only later urgent approvals alert. An
approval nobody answers expires after 12 hours and drops out of "what's waiting". A phone "yes" never approves
anything. Telegram has no alert priority, so an alert does not override Do Not Disturb: turn sound on for the bot's
chat on the phone. Nothing creates an urgent approval yet; the first action that needs one will set `urgent=True`.
`doctor` checks that the token and your id are set.

**Texting Ahmad.** With the bot set up, text it from your phone. Only plain text from your own Telegram account
in the private chat counts; anything else is ignored without a reply, and a text older than 10 minutes when core
reads it (core was off) is not acted on. You can ask for what Ahmad does when you ask by voice. You can say "no"
or "stop everything" (that halts Ahmad at once). A "yes", "carry on" and rules that loosen something work only at
the laptop, so a stolen phone or Telegram account cannot approve anything. If your request looks private, the
answer is not sent to Telegram: the bot says it is waiting on the laptop, and the laptop speaks and shows it.
Turn on Telegram's two-step verification, because whoever controls the account can text Ahmad. Core reads the
bot keys when it starts, so run `svc restart` after `deploy` to turn texting on.


The pipe name has a default, and you should leave it. If you ever change it, set `AHMAD_PIPE` twice: in `ahmad`'s
`ahmad.env` for core, and in your own user environment (`setx AHMAD_PIPE <name>`, then sign in again) for the voice
daemon and the chat window. They run as you and cannot read `ahmad`'s file. Core and the frontends must agree.

**5. Claude.** Open a window as that account with `runas /user:ahmad powershell`, install the native Claude Code
there so `claude.exe` is on its `PATH`, run `claude` once to sign in, and close the window.

**6. Start core**, elevated:
```powershell
powershell -NoProfile -ExecutionPolicy RemoteSigned -File "$env:ProgramFiles\Ahmad\ahmad-setup.ps1" svc install
powershell -NoProfile -ExecutionPolicy RemoteSigned -File "$env:ProgramFiles\Ahmad\ahmad-setup.ps1" svc start
```
If the task won't start, give `ahmad` the "Log on as a batch job" right (`secpol.msc`, Local Policies, User Rights
Assignment).

**7. Voice**, in a normal PowerShell, in the repository:
```powershell
powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\install-voice.ps1 -Start
```
It builds its own venv under `%LOCALAPPDATA%\Ahmad`, checks the Kokoro files and the speaker model against pinned hashes and adds the
Startup shortcut. Windows must allow desktop apps to use the microphone (Settings, Privacy & security,
Microphone). If another program owns the hotkey, set `AHMAD_HOTKEY` in `%LOCALAPPDATA%\Ahmad\voice.env`. A key needs a
modifier, like `win+alt+a`, except `home`, which works alone but then does nothing else in any program.

The speaker model is [WeSpeaker ResNet34](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM)
(CC BY 4.0, WeSpeaker authors).

**8. Check:** run the `doctor` step from the repository, as in step 3. It says what is broken and how to fix it.

## Updating
- **Models:** if a release changes `ahmad_local_model` or `ahmad_label_model`, run `ollama pull <name>` for the new
  one before `svc restart`. Without the label model the privacy check never runs; `doctor` reports it.
- **Core:** commit, run `deploy`, then `svc restart` from the elevated copy.
- **Voice:** run `powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\install-voice.ps1` again.
  It restarts a running frontend.
- **The elevated copy**, when `ops/ahmad-setup.ps1` changes: copy it next to the old one, review what changed,
  then replace the old one. Elevated:
  ```powershell
  $ahmad = "$env:ProgramFiles\Ahmad"
  Copy-Item C:\Users\<you>\ahmad\ops\ahmad-setup.ps1 "$ahmad\ahmad-setup.new.ps1"
  fc.exe /L "$ahmad\ahmad-setup.ps1" "$ahmad\ahmad-setup.new.ps1"
  Move-Item -Force "$ahmad\ahmad-setup.new.ps1" "$ahmad\ahmad-setup.ps1"
  ```

**To stop it running:** `svc disable` and `svc stop` (elevated), and delete `Ahmad voice`, `Ahmad window` and
`Ahmad hands` from your Startup folder (`shell:startup`; `Ollama` is there too, if you want the local model off as
well). To close hands that is already running (it may have restarted itself under Python):
```powershell
Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(ahmad-handsw|pythonw?)\.exe$' -and
    $_.CommandLine -match 'ahmad-handsw|-m ahmad\.hands\b' } | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
``` Also close the Ahmad chat window if it is open: deleting the shortcut does not
close it, and it keeps retrying core every 5 seconds until you do.

## Development
```powershell
uv sync --python 3.12 --extra voice    # without --extra voice the voice tests are skipped
uv run pytest -q
uv run ruff check .
$env:AHMAD_HOME = "$env:TEMP\ahmad-dev"; $env:AHMAD_WORK = "$env:AHMAD_HOME\work"
uv run ahmad hear "what time is it"    # one turn in-process, nothing else running
$env:AHMAD_OWNER = $env:USERNAME; uv run ahmad run    # core as yourself; in a new window, set the two paths too
uv run ahmad-voice file in.wav -o out.wav    # one spoken turn against that core, files instead of devices
```
`ahmad-voice file` and `say` need the voice files that
`powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\install-voice.ps1 -NoAutostart`
downloads. CI runs on Windows and also lints `ops/` with PSScriptAnalyzer and scans the history for secrets.
