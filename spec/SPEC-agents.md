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

## Not in this version
- Running by themselves. A repeating reminder to ask one works now.
- PDF and Word files: they need a new dependency. The owner saves them as text.
- The app builder plans and writes the task for a coding assistant. It does not build.
- The agent coach sees this conversation and the files it is given, not the owner's chats with other assistants.
- The data analyst draws no chart.
