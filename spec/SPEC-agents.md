# Spec: the owner's 20 agents

Owner, 2026-12-31, about a reel that lists 20 agents to build: "build them all", then "incorporate into ahmad". The list
is from the article "20 AI Agents To Build With Your 2x Claude Usage" (nelsonxlee.substack.com). The instructions are
written for Ahmad. Code: one table and one folder in `ahmad/agents.py`, one path in `Assistant._agent`.

## When one answers
- It is asked for by name ("ask my deal coach ...", "deal coach, ...") or by its own words ("log a decision"). Talking about
  one ("should I hire a data analyst") is no request. Stop, rules, built-in skills and Laree go first.
- For ten minutes after its answer, what is not a job for the laptop goes on with it.
- Only for the owner: the key, or a phone that is not limited. Answers are private and owner-only.
- Voice: a name counts only as the laptop heard it, never as Groq did.

## What it sees
- All: the request and the files in its own folder. All but the two that open web pages: `profile.md`.
- Mail: chief of staff, meeting strategist, promise keeper, deal coach. The newest 40 from people and the newest 40 sent, of
  the last 14 days or since the promise keeper's last run if that is shorter: promises in older mail are missed when it did
  not run for over 14 days. When there are more it is told so. When Gmail gives only part, the promise keeper stops, and the
  others go on and are told that there is no mail. Read with EXAMINE and BODY.PEEK.
- Calendar, today and tomorrow: chief of staff and meeting strategist.
- Mail and calendar pass the gate as `read.email` and `read.calendar`. Where the owner wants to be asked, the agent stops
  and he asks. After the yes they lie ready for that one agent for ten minutes, and the owner asks it again.
- Reminders, to-dos and notes: chief of staff, meeting strategist, promise keeper.
- The conversation: agent coach, red team, quality controller.
- What an agent said is not in the ordinary history, which later goes to any model: only that it answered.
- Only Claude is asked. When it does not answer, he says so: no other model gets this, or makes up a search.

## Files (owner, 2027-01-01)
- Text, Markdown, CSV, PDF, Word (.docx), Excel (.xlsx), photos, and recordings (MP3, M4A, WAV, OGG, FLAC).
  `core/readfile.py` reads the PDF, Word and Excel ones in a process of its own, killed after 60 seconds.
  `core/noteproc.py --recording` transcribes recordings locally on the laptop (up to 30 minutes / 20 MB,
  10-minute timeout, keys hidden) using core's checked Whisper files; nothing is sent elsewhere to transcribe.
  Each file is read whole or refused with the reason.
- For `agent-coach`, `.jsonl` Claude Code session files are accepted (on Telegram or in its folder), and the
  owner can run `ops\ahmad-setup.ps1 chats` (non-elevated, as themselves) to sync the newest sessions from
  `~/.claude/projects` into `agents\agent-coach\chats\claude-chats.md` with tool outputs, thinking blocks,
  `isMeta` lines and keys stripped. The `ahmad` account stays shut out of the owner's profile.
- PDF: the text of every page, and as a scan only the pages that are pictures, 20 at most. A page counts as one when it has
  under 200 characters and holds an image; on another page he is told that there is one. What was typed or ticked in a form
  and notes on a page are added to its text. Keys are hidden in text, not in scans and photos.
- Excel: each sheet as CSV, so it is added up by code too, with the values from when the file was last saved; refused when
  a formula has none. Comments and text boxes come as a text of their own. Word: also headers, footers, notes and comments, but not the
  numbers that Word gives to paragraphs by itself, nor its pictures. The agent is told both.
- By Telegram, from a phone that is not limited: 20 MB for all that is sent together. The caption names the agent. Without one
  the files wait in memory for 30 minutes and he asks. They are kept in `sent\<date time>`. A request that came with files
  gets those and what the owner put in the folder; another one gets the last that were sent, for 24 hours.
- Folders in `sent` are deleted after 30 days. Nothing else is.
- A piece goes to the phone as text, or as a Word file (`core/word.py`) when it does not fit in one message.
- "Remember for my agents that ..." adds a line to `profile.md`. Only for the owner, and "undo that" takes it back.

## Running by themselves (owner, 2027-01-01)
- "Run my deal coach every Friday at 9", with a job after it if it needs one; "stop running my deal coach"; "when do my agents
  run". Code: `ahmad/schedules.py` and `Server.run_agents`. Every day, every weekday or one day of the week, never monthly. Each
  agent has one schedule, and a new one replaces it. Off until the owner sets it, except two: chief of staff every weekday at
  8:00 and promise keeper every weekday at 17:00. Only the owner sets one or turns it on, anybody may turn it off, and "undo
  that" takes either back.
- At most 6 such runs a day, and he says which one he skipped. What the owner asks for does not count.
- Missed because the laptop was off: once when it is back, if it is still that day. The same after a stop or a pause of his
  autonomy. One that gets no answer is tried again twice, 15 minutes apart, and then says why.
- The result: at the laptop if the owner is there when it is done, said in short, and the piece is saved. Else on Telegram, with
  the piece, as text or as a Word file. With a limited phone it stays at the laptop.
- A rule such as "always ask me about email" holds. He asks, by Telegram when the owner is away but without ringing, and the run
  goes on by itself after the yes.
- It is not part of the conversation: "make it shorter" is not about it, and a question that was open stays open. Only the agents
  that talk back and forth remember what they asked, for when the owner answers them by name.
- Known limit: a run that is cut off because Ahmad or the laptop restarts is not done again that day.

## Tools
None, except `WebSearch` for the career agent, lead researcher and meeting strategist, and `WebSearch` with `WebFetch` for
the research analyst and competitor watcher. A page can hold instructions, and opening an address can carry words out. So
those two get no mail, calendar, profile, name or earlier talk: only the request, their folder and their own notes.
Known risk: a search by the other three can hold a word from what they saw. It goes to the search engine, not to a stranger.

## What it writes
- A piece goes to `agents\<name>\written`, under a new name each time. Nothing there is ever replaced, so a logged decision
  stays as it was. Its review is a file of its own, and a reminder is set for 90 days later.
- Promise keeper, lead researcher, competitor watcher and private tutor keep notes for their next run, in `notes\notes.md`.
  Each run replaces them.
- A finished piece gets a second look by a separate request, with the same material and talk: what is contradicted and what has no
  source is listed at its end. It is not repaired. The agents that talk back and forth are not checked.
- The audit log keeps which agent ran, never what was asked or written.

## Sums
No model adds up. For the finance chief Claude reads the amounts out of the files, and code makes the forecast of 13 weeks,
twice. For the data analyst code adds up each CSV column by week.

## Gmail drafts (Step 3)
- Agents that see mail (`chief-of-staff`, `meeting-strategist`, `promise-keeper`, `deal-coach`) may include up
  to 5 unsent reply draft blocks (`=== DRAFT ===` ... `=== END DRAFT ===`).
- Only blocks with one valid non-machine recipient address (no keys, no CRLF) and non-empty body are saved,
  through the existing `draft` policy kind into Gmail's Drafts folder via IMAP `APPEND` (never sent).
- If `draft` is set to ask or autonomy is paused, the piece is still saved and the drafts wait for approval.
- Audit keeps only `draft`, target `agents`, and the agent name — never recipient addresses or subjects.

## Not in this version
- Monthly schedules.
- The app builder plans and writes the task for a coding assistant. It does not build.
- The data analyst draws no chart.
- Known limit: a piece that could not be saved as a file is lost when the phone is limited during that same job. He says that it
  was not saved, and the owner asks again.
- Known limit: sent files that an agent refused can be used again within a day if Ahmad starts again and Windows had refused both
  to rename their folder and to mark it.
