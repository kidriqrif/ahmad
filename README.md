# Ahmad

Always-on, voice-first personal assistant that runs on this laptop, on Windows 11. Work happens on
`agent-staging`. The owner reviews and merges into `main`.

Status: **Phase 1 walking skeleton.** Press a hotkey, ask in English, and Ahmad answers out loud: time, date,
Singapore weather for today and tomorrow, web search, reminders and timers, or a chat with Claude or NVIDIA NIM. Every
action passes one policy gate and lands in an append-only audit log. See
[spec/phase1-capability-map.md](spec/phase1-capability-map.md), [docs/models.md](docs/models.md) and
[docs/voices.md](docs/voices.md).

## Use it
- **Talk:** press <kbd>Win</kbd>+<kbd>Alt</kbd>+<kbd>A</kbd>, wait for the two-note chime, and speak. Ahmad
  answers, then listens for 8 more seconds for a follow-up. Press the hotkey while he's talking to cut him off.
- **Better hearing (optional, off):** put `GROQ_API_KEY=` and a free key from console.groq.com in
  `%LOCALAPPDATA%\Ahmad\voice.env`, and run step 7 of the setup again. The laptop still hears you first. If it was your
  voice, and not one of the things below that only the laptop may hear, the recording then goes to Groq, whose larger model
  hears better. If Groq takes over 2.5 seconds, fails, or the free 100 requests a day are used up, he uses what the
  laptop heard. A yes, "carry on", a rule, your name, "remember that", a call, "undo that", your email or calendar, a decision for Laree or the wake word's switch counts only if the laptop itself heard it, and is then not sent, and nor is a stop or a "keep it local". A job on the laptop can come from what Groq heard, with the same checks on every step. A stop that only Groq makes out comes that much later. In a
  small test with made-up voices it was no more accurate than the laptop ([docs/benchmarks.md](docs/benchmarks.md)). Before Ahmad has learnt your voice, whoever
  presses the key is sent too. Remove the line to turn it off.
- **Wake word (2026-12-19):** once Ahmad has learnt your voice, say "hey Jarvis", wait for the chime, and ask. It
  runs on the laptop (three small openWakeWord files, fetched by `ops\install-voice.ps1`; no audio is kept and no
  score is logged), so the mic stays open while he is idle, the same as any wake word. Anyone's "hey Jarvis" before
  he has learnt your voice does nothing. A turn started this way is not verified, like the follow-up window: he can
  answer, remind and read, but laptop work, a "yes" and your name or facts still need the key. Say "turn off the
  wake word" to close the mic (it stays off across restarts; turning it back on needs the key), or set `AHMAD_WAKE=0`
  in `%LOCALAPPDATA%\Ahmad\voice.env`. Very short commands ("pause") may not pass the voice check without the key.
- **Only your voice:** Ahmad learns it from your first six hotkey requests (say a full sentence; nothing to set
  up, and no audio is kept). From then on he answers only you: anyone else who presses the hotkey is told
  "Sorry, I only answer my owner.", and "stop" still works for anyone. In the 8-second follow-up, very short
  replies like "yes" need the hotkey. If he stops recognising you (a cold, a new microphone), type in the chat
  window, or delete `%LOCALAPPDATA%\Ahmad\voice\owner.npy` to have him learn again. It is a filter, not a
  lock: a recording of you passes, and if the check itself breaks, the hotkey answers whoever presses it.
- **Reminders:** "remind me at 5 to leave", "remind me in 20 minutes to check the oven", or for a day or a date:
  "remind me on Friday to pay rent", "next Monday at 9", "on 3 January", "on the 5th", "the day after tomorrow",
  "in two weeks". With no time he takes 9 in the morning, and he reads back the day, date and time, so listen for a
  wrong one. When the words can mean two times he says so and sets nothing: say it again with the date.
  "Every day at 8", "every weekday morning" and "every Friday at 6" repeat until you cancel them; say them before what to do.
  Other repeats, such as every two hours or once a month, are not supported. "Cancel my reminder to take pills" cancels just that one.
  If it is set for two times, add the time ("at 9 pm"), or say "reminders" or "stop reminding me to take pills" to cancel both. "Call me" and "wake me up" can repeat too, set by key press, by text or on a call.
- **This laptop:** ask "how much battery do I have", "how much RAM is free", "how much disk space is left",
  "how long has my laptop been on", "what are my laptop specs" or "how's my laptop doing". Windows answers at
  once, with no model and no internet. Deeper questions (installed programs, what is using memory) he looks up
  on the laptop. The make, processor, memory, disk size and Windows version also go with requests to whichever
  model answers.
- **Your name:** press the hotkey and say "my name is …". He reads it back, so say it again if he heard it wrong.
  He keeps it across restarts, and it goes with your requests to whichever model answers, online ones included.
  "Forget my name" removes it and starts a fresh chat.
- **About you:** press the hotkey and say "remember that I …" or "remember my …". He keeps it across restarts, and it
  goes with every chat request at the laptop to whichever model answers, online ones included, and with a
  text or a call unless you have limited the phone. He starts on an answer while he works out whether you asked for a job on the laptop, so it goes with
  some of those requests too, and so does the conversation so far. After "use NIM" he works that out first. "What do you know about me" reads it
  back, and "forget everything about me" clears it and starts a fresh chat. He won't keep passwords, PINs or long
  numbers.
- **Stop:** say "stop everything". He only hears you during a turn or after "hey Jarvis", so if he isn't listening, press the hotkey
  first (that also cuts him off mid-sentence). He stays stopped, even across restarts, until you press the hotkey
  and say "carry on".
- **Type instead (developer tool):** `& "$env:LOCALAPPDATA\Ahmad\venv\Scripts\ahmad-voice.exe" send "what time is it"`.
- **Pick a brain:** add "use Claude for this" or "use NIM". Both are online. There is no offline model (removed
  2026-12-14 at the owner's word, to free memory and disk), so what you ask goes to NVIDIA or Claude, including what
  sounds private (passwords, bank, medical). "Do it locally" is refused and nothing is sent. Anything shaped like an
  API key or a private key is never sent: a request holding one is refused, and one Ahmad reads on screen or in a file
  is hidden first. A key of a shape he does not know goes through, and with Groq on, so
  does the recording of one you say out loud. A question that counts as simple goes to NIM, and to
  Claude's small Haiku model while NIM is down (decided 2026-12-14). Haiku also stands in for the "does this need the
  laptop?" check. It is slower, by several seconds, and counts against your Claude plan.

- **Work the laptop:** by voice (with the hotkey, so Ahmad is sure it is you) or in the chat window, say "open
  notepad", "open my downloads", "what's open", "what's on my screen" or "make a file on my desktop called test that
  says hello" (no model plans that one, and it never replaces a file), or ask for something longer, such as
  "click save in notepad" or "delete the old notes file". Ahmad can read windows and files, open programs, files
  and web addresses, click and type into controls, copy to the clipboard, write, copy and move files, delete to
  the Recycle Bin and run programs. Deleting and overwriting always go to the Recycle Bin first. He never
  presses a button that would send a message or pay: he stops and leaves that one to you. He stays out of
  password managers and Windows security prompts, and he never reads a password field. He cannot see or work
  windows that run as administrator, or the lock screen. Text on screen that is shaped like an API key is hidden
  before a model sees it. What he reads is not shown to one when it was asked for by a key file's name (`.env`,
  `.pem`) or holds lines like `API_KEY=...` or `PASSWORD=...`; a key written any other way can get through.
  Everything else he reads, private or not, goes to NVIDIA or Claude. A longer request is planned a few steps at a
  time (up to 5 in one answer, stopping at the first that fails), at most 15 steps and 5 minutes: a simple one by
  NVIDIA NIM (Claude takes over if NIM fails) and a complex one by Claude. NIM's planning is not measured yet:
  watch it, and check what it did. You can use the mouse and keyboard while he works, but he brings
  windows to the front, so what you type can land in one of them. "Stop everything" is what stops him. He looks at
  the result before he says a longer job is done, and says so if he can't tell. For that the titles of your open windows
  go to the same models more often. The details are in
  [spec/SPEC-ahmad-hands.md](spec/SPEC-ahmad-hands.md).
- **The Android phone:** plug it into the laptop with USB debugging on, and say what you want with the word Android in
  it: "what's on my Android", "open maps on my Android", "message Sam on my Android that I'm late". Ahmad reads its
  screen as text and taps, types, scrolls, changes settings and copies files. He sends a message there when you ask
  for it, but leaves paying, and bank and wallet apps, to you. What is on its screen goes to the same models as the
  laptop's. It needs Google's tools once: `winget install Google.PlatformTools`. To keep the screen on while it is
  plugged in: Developer options, Stay awake.
- **Carousell:** say "handle my Carousell" and Ahmad answers buyers in the app on the plugged-in phone. He asks whether
  they want self collect or delivery, takes at most 15% off (S$1 off a card of S$10 or less) when asked, tells you when
  someone wants to meet or asks something he can't answer, and tells you what was bought. Answer him with "tell", the
  buyer's name and your message. "Stop handling my Carousell" ends it. See
  [spec/SPEC-carousell.md](spec/SPEC-carousell.md).
- **Lessons from laptop jobs:** when a step of a longer job fails and another way then works, Ahmad may keep a one-line
  note, such as "In Notepad, Save is under the File menu", and he says it when he keeps it ("Noted for next time").
  The notes (at most 20, the oldest makes room) go with every later planned job to whichever model plans it, online
  ones included. Nothing is kept from a job he recognises as private, and a note with a digit, a path or an
  address in it is dropped. "What have you learnt" reads them back, "forget what you learnt" clears them all and
  starts a fresh chat. A note can still be wrong, or planted by a web page or file he read, and he does most laptop
  work without asking first: if one sounds odd, clear them.
- **Volume, music and lock (instant, no model):** say "turn the volume up" or "down" (or "louder", "quieter", "volume
  to 40 percent"), "mute" (it flips mute on and off, like the key), "pause", "resume the music", "skip" or "previous
  song", and "lock my laptop". Each runs one fixed Windows program through hands, with the hotkey like any laptop
  request. Volume and media work by pressing the keyboard's own keys, so they go to whatever is playing. Say "play"
  alone and he won't act on it.
- **He speaks up on his own:** a warning when the battery reaches 20 percent and again at 10 while you are not
  plugged in, and when the main drive has under 10 GB free (once a day, not at night). Between 8 a.m. and 12 noon,
  once you have asked him something by voice, in the window, by text or on a call, he also reads you a short brief, once a day: the
  date, the weather, your reminders and open to-dos. It is spoken and shown on the laptop, and texted to you unless you
  have limited your phone. Ask for it any time with "brief me", "catch me up" or "good morning". Turn it off with "turn off the
  morning brief" (and the warnings with "turn off the warnings"; "turn on ..." brings them back). Nothing is said
  while he is stopped, and it waits until the voice program or the window is connected, or can be texted.
- **An evening check-in:** between 6 and 10 p.m., after you first ask him something, he says once how many
  reminders and to-dos are open and offers to set a reminder for tomorrow. Ask any time with "good evening" or
  "evening check-in"; turn it off with "turn off the evening check-in".
- **Dark screens at night:** between 10 p.m. and 7 a.m., after 10 minutes without touch, mouse or keyboard, he drops every
  screen to its lowest brightness. A video that plays keeps them bright. The next input brings each
  back to what it was, also when it comes long after 7. Turn it off with "turn off the night dimming". It is done by the voice program, so that has to run. An outside monitor
  must allow it (DDC/CI in its own menu).
- **Tidy my desktop:** "tidy my desktop" moves the loose files on your Desktop into one new folder called
  "Tidied <date and time>", with a folder inside for pictures, documents, media, archives, programs and
  other. Files are only moved: nothing is deleted or overwritten, and putting it back is one drag. Shortcuts, folders, password databases and key files
  stay where they are. It is done by wording alone, with no model, using the existing file move.
- **Email (2026-12-19, setup needed):** say "any new email" and he tells you how many unread mails from people
  you have and who wrote about what (the Primary tab, no lists or no-reply senders; no model is asked, and he
  never reads out what a mail says). Say "draft my replies" and he writes a reply to each of your newest five and
  saves them in your Gmail Drafts, unsent: you read them in Gmail and press send yourself. He cannot send,
  delete, archive or mark mail as read. Only for that request, the five mails go to NIM or Claude as text, and a mail he has
  drafted is not drafted again. If you ask for your brief ("brief me"), he adds how many new mails from people
  there are. To set it up, put `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` (Google account > Security > App
  passwords) in the staging env file and run `ahmad-setup.ps1 import-env`. See `spec/SPEC-email-drafts.md`.
- **Your 20 agents (2026-12-31):** say or text the name of one and the job: "ask my chief of staff what needs me",
  "contract reader, what am I signing", "red team my plan to ...", "log a decision". They are: chief of staff, contract
  reader, agent coach, finance chief, career agent, meeting strategist, promise keeper, lead researcher, deal coach,
  customer listener, competitor watcher, content studio, app builder, data analyst, process writer, research analyst,
  private tutor, red team, decision journal and quality controller. An answer to their question, or "make it shorter",
  works for ten minutes. Each has a folder in `C:\ProgramData\Ahmad\work\agents` (made the first time you ask one):
  put your files there (PDF, Word, Excel, text, Markdown, CSV or a photo), and fill in `profile.md` once, or say
  "remember for my agents that my best customer is Acme" ("undo that" takes it back). Or send a file to Ahmad on
  Telegram with the agent's name and the job as its caption; without a name he asks who it's for. Send it, don't forward
  it: forwarded messages are ignored. Up to 20 MB, and he uses only the last files you sent, for a day, next to what you
  put in the folder yourself. Files you sent are deleted after 30 days; what you put there and what they write never is.
  Scans and photos go to Claude as they are, so a password in one is not hidden: at most 20 scanned pages for each file.
  A locked or damaged file, or one that is too long, is refused, never half read. What they write is saved in `written`
  in that folder, and a text also gets it: as a Word file when it is too long for one message. A second look at each piece lists what is
  wrong or has no source at its end, but not for the app builder, private tutor, decision journal and quality controller. They only read and write: they send, book, pay and change nothing. They work only
  when he is sure it's you, and only with Claude: your files, and for some your mail, calendar, reminders and notes, go to
  it. It can take a few minutes for one that searches the web. They can also run by themselves:
  "run my deal coach every Friday at 9", "stop running my deal coach", "when do my agents run". The chief of staff does so every
  weekday at 8:00 and the promise keeper every weekday at 17:00, until you say stop. You hear the result at the laptop, or get it
  on Telegram when you're away. At most six run by themselves in a day. See [spec/SPEC-agents.md](spec/SPEC-agents.md).
- **Laree's marketing, HR and operations:** say "how's Laree doing", or give him a job with the word Laree or a team in
  it: "write an Instagram post for Laree", "my HR should write a job ad for a beta coach", "what should operations do
  first". He reads every document in Laree's public GitHub repository (a fresh copy once a day), and checks its automatic
  jobs and its two sites. Then "make it shorter" and the like work for ten minutes. What he writes is saved in
  `C:\ProgramData\Ahmad\work\laree`, and a text also gets it as the reply. He only drafts: he posts, sends and hires
  nothing. When a job or a site is failing, your morning brief says so. For what the repository doesn't say (pay, plans,
  people), say "remember for Laree that the price is ten dollars" ("undo that" takes it back), or
  write it in `about.md` in that folder yourself; it goes to the model that answers, but only when he is
  sure it's you: the key, a call, or a text from a phone you have not limited.
  Once a week, on the first weekday morning you ask him something, he writes a plan by himself: what broke, what changed
  and the three things to do. It follows up on last week's. "Turn off the weekly plan" stops it.
  He can also know Laree's numbers (people, sessions logged, errors; never who): run the SQL under "Let the assistant read
  the totals" in Laree's runbook, put the key it shows in `%USERPROFILE%\.ahmad-staging\ahmad.env` as
  `LAREE_TOTALS_KEY=...`, then `import-env` and `svc restart`. Like `about.md`, they never go to a phone you have limited by text.
  "Suggest a video angle" gives one idea for Laree's videos, from its documents and from how your videos do. It goes into
  your `brief.md` only after your yes ("undo that" takes it out), and one you turn down does not come back.
  "Make promo videos for Laree, aimed at a global audience" starts the video factory below: he writes the brief from Laree's
  documents, tells you all that the videos may claim, and begins after your yes. Ask again with another wish to change it.
  "Stop making videos" and "turn on the videos" do what they say. See
  [spec/SPEC-laree.md](spec/SPEC-laree.md).
- **Calendar (setup needed):** say "what's on my calendar today" (or "tomorrow", "this week", "on Friday"),
  "what do I have tomorrow", "am I free tomorrow" or "when's my next meeting". He says times and titles, five at
  most and then how many more. It is read only, and no model is asked. At the laptop it needs the key; on a call it
  is said aloud; a text is answered by text. One-time setup:
  1. In Google Calendar on the web: Settings, your calendar, "Integrate calendar", and copy the "Secret address
     in iCal format". **Never paste it into a chat:** whoever has it can read that calendar. "Reset" beside it
     kills a leaked one.
  2. Put the line `GOOGLE_CALENDAR_ICS_URL=...` in `%USERPROFILE%\.ahmad-staging\ahmad.env`.
  3. Run `ahmad-setup.ps1 import-env` and type `ahmad`'s password. It moves the line and wipes the file.
  4. Restart core (`svc restart`, elevated window).
- **Small things, instant (2026-12-19):** "what is 12 times 7" (also percent of, squared, plus, minus, divided
  by), "roll a dice", "flip a coin", "pick a number between 1 and 50", "what's in the news" (headlines from the
  free BBC world feed, read as they are; change `AHMAD_NEWS_URL` for another https feed), "read my notes" (your
  three newest) and "what can you do". No model is asked for any of them.
- **What you say aloud is not written out:** the window shows only what you type, what he answers to that, and what he
  has to tell you, such as a reminder. Nothing of a voice turn appears in it.
- **Work the laptop by text or on a call:** the same as at the laptop, with the whole answer sent back. "Stop
  controlling the laptop by text" limits the phone again; see "Texting Ahmad".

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
and how they ended, never what was typed or read. The mic is open while you're in a turn, and
while Ahmad waits for "hey Jarvis" (see below; "turn off the wake word" closes it). Notes and to-dos live in `%ProgramData%\Ahmad\work`, which you and `ahmad` share. Docker Desktop runs in your
session, so web search works once you've signed in.

## Setup
Every step is safe to run again. The commands are for Windows PowerShell. Web search needs Docker Desktop.

**1. Review the script that needs administrator rights.** Anything running as you can change your copy of the
repository, so the `deps`, `user` and `svc` steps run only from a copy that only administrators can change.
An **elevated window** here always means one opened like this: press Win+R, type `powershell -NoProfile`, press
Ctrl+Shift+Enter. An ordinary elevated PowerShell first runs your profile script, which any program running as you
can write, so that script would get administrator rights. Replace `<you>` with your user folder, in an elevated window:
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

**3. Search and the first release**, in a normal PowerShell, in the repository:
```powershell
powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\ahmad-setup.ps1 search
powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\ahmad-setup.ps1 deploy
```
`deploy` builds the committed `HEAD` as `ahmad`, so it asks for that account's password.

**4. Keys.** Put `KEY=value` lines in `%USERPROFILE%\.ahmad-staging\ahmad.env`, using the keys in
`ops/ahmad.env.example`, and save the file as UTF-8 (Notepad does; `>` in Windows PowerShell writes UTF-16, which is
refused). Then run the `import-env` step the same way. It merges them into `ahmad`'s own `ahmad.env` and deletes the
staging file. A line it can't parse stops the import, and both files stay as they were. Core reads the keys when it
starts, so if it is already running, run `svc restart` from the elevated copy, in an elevated window (step 1).
`NVIDIA_API_KEY` (free) keeps simple questions off your Claude plan: without it, Claude's Haiku answers them.

**Phone alerts (free).** An approval marked urgent alerts your phone at once. Any other approval alerts it once
you have not answered it at the laptop for 3 minutes (you can still ask "what's waiting" any time). Alerts come from a Telegram bot of your own:
1. In Telegram, open @BotFather, send `/newbot`, and follow the questions. It gives you a token. Keep it secret:
   whoever holds it can speak as the bot.
2. Open your new bot and press Start, then send it one word. Telegram does not let a bot message you before that.
3. Open `https://api.telegram.org/bot<token>/getUpdates` in a browser, with your token in place of `<token>`, and
   copy the number after `"chat":{"id":`. That is your Telegram id.
4. Put both in `ahmad.env` as `TELEGRAM_BOT_TOKEN=` and `TELEGRAM_OWNER_CHAT_ID=`, then run `import-env`.

The alert says what the approval is for (the same fixed sentence every time if you have limited your phone). If you haven't answered, it is sent again every 10 minutes, up to
12 attempts for each approval; a failed attempt counts, and time while Ahmad is halted does not, so it can alert
again after you resume. If Telegram refuses an alert (an HTTP 403 before you pressed Start, say) or the address isn't
https, that approval is not alerted again, even after you fix the setting; only later approvals alert. An
approval nobody answers expires after 12 hours (one for a reminder: when it is due) and drops out of "what's waiting". Text back
"yes" or "no" to answer it, or "what's waiting" to be asked again. A "yes" answers the
question he last asked before it, or the message you reply to. When a reminder came in between, or it is settled already, he asks again; once you have talked about something else, text "what's waiting" first. On a limited phone a "yes" in a text never approves anything (on a two-way call a spoken "yes" can approve the one approval he has just read; see below). Telegram has no
alert priority, so an alert does not override Do Not Disturb: turn sound on for the bot's
chat on the phone. An approval counts as urgent only when you asked for it yourself and it has a due time within 12 hours: today
that means a reminder or timer that has to wait for your okay (autonomy is paused, your rules file is broken, or
your rules say to ask). Ahmad's code decides this, never a model, and nothing Ahmad read can make it urgent.
`doctor` checks that the token and your id are set.

**Ring (optional, ring only).** If an urgent approval is still unanswered at the first repeat alert, or any
other approval at its first alert (it has already waited 3 minutes), a second Telegram account of yours (the "ringer") also rings your own account, at most 3
times for each approval; Ahmad does not speak on the call (unless you turn on two-way calls, below). Generate its four settings on your own terminal with
`uv run python -m ahmad.core.ringer login` (it appends them to `%USERPROFILE%\.ahmad-staging\ahmad.env`), then run
`import-env`; `uv run python -m ahmad.core.ringer ring` tries one call first. Allow calls from the ringer in
Telegram's privacy settings. Telegram may ban the ringer, so never use your main account. If your Google
Calendar says you are busy, he texts and does not ring; run `uv run python -m ahmad.core.freebusy login` once on
your own terminal (then `import-env`, one after the other, never at the same time) to let him ask. With no
calendar settings he rings as usual.

**Call Ahmad (optional).** With `AHMAD_CALLS=1` you can also call him: call the ringer account from your own Telegram
account (save it as a contact first; a bot cannot be called). In the ringer's own Telegram privacy settings, allow calls
from you. He says "Hey, it's Ahmad. What do you need?" and then it
is a two-way call like the ones below. He picks up only for your account; to anyone else it just rings. It rings a few
seconds longer than you may expect, because he loads his voice only then. He does not pick up while the laptop sleeps, while
he is stopped, or for a few seconds after a call. A small extra process waits for your call all the time, so stop Ahmad
(`svc stop`) before you use the ringer's own commands (`login` and `ring`): two programs using the ringer at once would sign
it out. Whoever holds your unlocked phone, or is signed in to your Telegram account, can call him
whenever they like, work the laptop, and approve what they ask for with a spoken "yes".

**Ask him to call you.** With `AHMAD_CALLS=1`, text the bot "call me" (or `/call`, "pls call me", "give me a call" and the like) and he rings you from the ringer
account, then talks as above. He rings even when your calendar says you are busy, because you asked. If you do not pick
up, he does not try again.

**Calls at a set time.** With `AHMAD_CALLS=1`, say, type or text "call me at 7", "wake me up at 6 30", "call me in
20 minutes" or "ring me on Friday at 9 about the dentist". He rings at that time and starts by saying why. It works
with no window open, and even when your calendar says you are busy. If he cannot ring, or you do not pick up, he sends
one text and keeps it for the laptop (a phone you have limited gets the text without the reason). He rings once. More than 15 minutes late (the laptop
was off, or he was stopped), he does not ring and only keeps it as missed. "Wake me up" with no "p.m." means the
morning. The laptop has to be on and awake.

**Two-way calls (optional).** With `AHMAD_CALLS=1` in `ahmad.env`, when you answer the ring Ahmad says the alert,
reads the first approval still waiting, and then talks with you. He listens to each reply and answers out loud, and
reads the question again if you did not answer it. A spoken "no" rejects the approval he has just read. A spoken "yes"
approves only that approval, and only while it is still waiting; any other "yes" approves nothing. Everything you can
ask at the laptop works on a call. On a phone you have limited he still works the laptop on a call, but a name, your
saved facts (keeping or listing them), the email skill, resuming him and anything that loosens a rule are
refused there and left for the laptop. A stop word on a call does not halt him: he says it is only taken at the
laptop or by text. A goodbye ends the call, and a call lasts at most 7 minutes. He says every answer
on the call, private ones too (your notes, what is on the screen), so anyone near your phone can hear them. He
remembers them for a follow-up in that call ("open the second one"), and the laptop keeps them in its chat history
afterwards, so they can go to the online models with what you ask next there. On a phone you have limited, a call
never sees a private turn from before it, from an earlier call, or one typed or spoken at the laptop or texted meanwhile,
and a text never sees a private turn. What you say goes to the same online models
as anything else you ask him. No recording or transcript is saved. What a request does (a reminder, a note, a rule, an
approval) is stored and audited like any other request. A chat answer may use your name (and the facts he keeps, unless you have limited the phone), and a
laptop task may read out what is on the screen. Separately, an answer you did not get to hear is texted to you, or kept on the laptop as
a reminder if you have limited the phone or the bot is not set up, and the audit log records the call's timing and count. `deploy` installs the `calls` extra; run the
`calls` step once, the same way as `deploy`, to copy the speech models from your own folders (nothing is downloaded; on a
new machine do step 7 first, then run `& "$env:LOCALAPPDATA\Ahmad\venv\Scripts\ahmad-voice.exe" fetch --stt small.en`),
then `svc restart` (elevated window, step 1). Run `calls` again when an update changes the speech model: until then
there are no two-way calls. If the call program or its speech models fail before the phone rings, you get the plain ring and the
text; if the ringer is not set up or signed in, only the text. If two calls in a
row fail before you could talk (Telegram refuses the call, the audio never connects, or the call process dies), the
next 6 hours of rings are plain rings, noted as `call unavailable` (`recent_failures`) in the audit log; a call that
connects clears the count, and a restart forgets it. Do not run the ringer's `login` or `ring` commands during a call.
See `spec/SPEC-calls.md`.

**The window.** It starts full screen (F11, or Escape on Home, turns that off). Closing it hides Ahmad in the system
tray: click the moon there to open him again, or right-click it to quit. While you are in another program, a small pill at
the top of the screen shows a reminder that came, a running timer, or that he is working your laptop. Click it to open
Ahmad, or the cross to put it away. It stays away from full-screen games and videos. Behind it is Van Gogh's "The Starry Night".
Home has Ahmad's state, your next reminders and a few figures, with a menu on the left.
Ask something aloud and the answer fills the screen, then the page before it comes back.
Pages also open by themselves when there is something to tell (an approval waiting, a reminder, a video, Ahmad
stopped) and close by themselves. "Details" (or F2) has everything else (spec/SPEC-window.md). Say or type "show the
dashboard" (also "open", "pull up" or "bring up the dashboard") and the window comes forward on Home. "Show my
reminders", "show my videos", "show the chat", "open the Ahmad tab" and "show details" do the same for that page.

**Video factory (optional).** Ahmad can make short faceless videos that promote your web app and post them to
your YouTube channel (spec/SPEC-uploads.md, section 7). Sign in once on your own terminal with
`uv run python -m ahmad.core.youtube login` (it can upload videos and see how they do, never change or delete one), then `import-env`. Say "make videos for Laree" and he writes the brief for your yes, or put a `brief.md`
(name, URL, what it is, allowed claims, things never to say, angles, and the screens to show) in `%PROGRAMDATA%\Ahmad\work\video`, and
the two Kokoro voice files in its `models` folder; he does nothing until the brief is complete. One after the
other, with no daily limit of his own (only the platforms' limits), he writes a script that stays inside the
brief, takes pictures of the app's real screens (never drawn or stock ones), reads it
in his own voice, burns in captions and uploads it, then texts you the link. A video takes a few minutes. Videos are private until
you set `YOUTUBE_PRIVACY=public`. "Stop" halts it. The videos say they are made with AI.
He learns from the results: 12 days after a public video goes up he reads the views and the share watched of its
first week, then makes more of the angles that do well and fewer of the others, and texts you a short summary once a
week. This needs the YouTube Analytics API turned on in your Google project (free) before you sign in. If you signed in
before December 24, 2026, delete the `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` and `YOUTUBE_PRIVACY` lines from
`~/.ahmad-staging/ahmad.env`, if they are there, sign in again, and put your `YOUTUBE_PRIVACY` line back before `import-env`; uploads keep working until then.
Crossposting to Facebook, Instagram and TikTok works the same way: log in once per platform
(`uv run python -m ahmad.core.meta login`, `uv run python -m ahmad.core.tiktok login`), `import-env`, then list the platforms in
`CROSSPOST_TO`. Nothing is posted anywhere until a platform is listed. Unaudited TikTok apps post privately only.
Crossposting starts only once `YOUTUBE_PRIVACY=public`, so you check the first video privately on YouTube first, and
videos made while it was private are never crossposted afterwards. Facebook and Instagram posts are public from the
first one (only TikTok is held private until it is audited), so switch the platforms on one at a time.

**Texting Ahmad.** With the bot set up, text it from your phone. Only plain text or a voice note from your own Telegram account
in the private chat counts; anything else is ignored without a reply, and a text older than 10 minutes when core
reads it (core was off) is not acted on. A text counts like the key press at the laptop: you can ask for everything
Ahmad does, say "yes", "no", "carry on" or "stop everything" (that halts him at once), change his rules, and you get
the whole answer by text, private ones and what he saw on the screen too. An answer comes only where you asked. Reminders,
warnings and the morning brief are said at the laptop while you are using it, and texted when you are not. Only when Telegram
cannot be reached do you get both: said at the laptop, and texted once it works again.
What Telegram does not take is texted once it works again. On a call you also get by text what you did not
hear and whatever he writes for Laree. So whoever holds your unlocked phone or your Telegram account holds Ahmad and the laptop: turn on
Telegram's two-step verification.
**To limit the phone,** say or text "stop controlling the laptop by text". A text can then no longer work the laptop,
approve, resume him or loosen a rule. Only the laptop lifts it: "let me control the laptop by text".
A voice note (up to 2 minutes) is turned into text on the laptop and treated as if you had typed it. It needs
the speech model that `ahmad-setup.ps1 calls` sets up (calls themselves may stay off). Type an urgent stop: one
in a voice note counts only once the notes before it are done.
On a limited phone, whoever answers a two-way call can still approve the item he reads out and work the laptop. If
a texted request or its answer looks private there (a
list of words: passwords, bank, medical and the like), the answer is not sent to Telegram: the bot says it is waiting
on the laptop, and the laptop speaks and shows it. A two-way call does not: he says
everything there, to whoever is on the line.
Core reads the
bot keys when it starts, so run `svc restart` (elevated window, step 1) after `deploy` to turn texting on.


The pipe name has a default, and you should leave it. If you ever change it, set `AHMAD_PIPE` twice: in `ahmad`'s
`ahmad.env` for core, and in your own user environment (`setx AHMAD_PIPE <name>`, then sign in again) for the voice
daemon and the chat window. They run as you and cannot read `ahmad`'s file. Core and the frontends must agree.

**5. Claude.** Open a window as that account with `runas /user:ahmad powershell`, install the native Claude Code
there so `claude.exe` is on its `PATH`, run `claude` once to sign in, and close the window.

**6. Start core**, in an elevated window (step 1):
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
- **Core:** commit, run `deploy`, then `svc restart` from the elevated copy, in an elevated window (step 1). When the
  speech model changes (last on 2026-12-26, to `small.en`), run `calls` between the two, or calls and voice notes
  stop working. If `calls` says the model is not in the cache, first run
  `& "$env:LOCALAPPDATA\Ahmad\venv\Scripts\ahmad-voice.exe" fetch --stt small.en`.
- **Back to an older core:** let a video that is being made finish first; an older version starts it again. Write down your
  repeating reminders and calls too ("what are my reminders"): one from before 2026-12-27 says each once and ends it, so set them again.
  Then `git checkout <the last good commit>`, run `deploy`, `svc restart` and the voice step below. To go forward again, run
  `git checkout agent-staging` and the same three steps. `deploy` always builds the commit that is checked out; one built before is ready at once.
  A `doctor` from before 2026-12-29 then calls the store broken because its version is newer. Ignore that only if the detail shows a
  higher first number (`schema v9/8`) and ends in `private`, whatever repair it offers; look into anything else it says about the store.
- **Voice:** run `powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\install-voice.ps1` again.
  It restarts a running frontend.
- **The elevated copy**, when `ops/ahmad-setup.ps1` changes: copy it next to the old one, review what changed,
  then replace the old one. In an elevated window (step 1):
  ```powershell
  $ahmad = "$env:ProgramFiles\Ahmad"
  Copy-Item C:\Users\<you>\ahmad\ops\ahmad-setup.ps1 "$ahmad\ahmad-setup.new.ps1"
  fc.exe /L "$ahmad\ahmad-setup.ps1" "$ahmad\ahmad-setup.new.ps1"
  ```
  Only when you have read the differences and they are what you expect:
  ```powershell
  $ahmad = "$env:ProgramFiles\Ahmad"
  Move-Item -Force "$ahmad\ahmad-setup.new.ps1" "$ahmad\ahmad-setup.ps1"
  ```

**To stop it running:** `svc disable` and `svc stop` (elevated window, step 1), and delete `Ahmad voice`, `Ahmad window` and
`Ahmad hands` from your Startup folder (`shell:startup`). To close hands that is already running (it may have
restarted itself under Python):
```powershell
Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(ahmad-handsw|pythonw?)\.exe$' -and
    $_.CommandLine -match 'ahmad-handsw|-m ahmad\.hands\b' } | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
```
Also quit the Ahmad window from its tray icon: deleting the shortcut does not close it, and it keeps retrying core every 5 seconds until you do.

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
