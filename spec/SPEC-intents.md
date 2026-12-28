# Spec: intents — V1

> **2026-12-14, owner decision:** the local (Ollama) models are removed and every brain is online. What this
> file says about a local model or the on-laptop privacy check is history. See `README.md`.

Status: implemented, including rule commands, approval replies and undo (Phase 1). Module map:
`spec/phase1-capability-map.md`. Depends on `policy`.

## Objective
Turn the owner's spoken commands into actions locally, before any brain sees the words. Ahmad listens in English and
answers in plain English.

## Behaviour
- **Normalising.** Lowercase the transcript, drop apostrophes and punctuation (a colon survives only inside a clock
  time such as 7:30), and drop a leading "Ahmad"/"Ahmed" and any greeting before it ("hey", "okay").
- **Kill switch.** It matches whole words anywhere in the utterance, so "Ahmad, stop everything" and "can you stop
  everything you're doing" both halt, but "stop allowing that" doesn't. It runs first, with no brain, model or
  network call, and sets core's halt state. Core handles it inline, so it is never queued behind a
  brain call. A false match only stops Ahmad, which is the safe direction. The owner says "carry on" to resume.
- **Other commands** must match the whole normalised utterance, after dropping "please", "can you" and "could you".
  Anything else passes through unchanged to skills and the brains.
- **Tightening vs loosening.**
  - Commands that make Ahmad do less always work: halt, pause autonomy, start fresh.
  - Commands that make Ahmad do more need a verified speaker: resume after a halt, resume autonomy. Without it,
    Ahmad refuses and says why, so a TV or another person can't loosen anything.
  - Until the wake-word speaker check exists, a turn started with the hotkey is verified (someone is physically at
    the laptop), and so is a message typed in the chat window (owner decision, 2026-12-07). A turn heard in the
    follow-up window is not. The `ahmad hear` harness takes `--verified`. The speaker check that exists now
  (`ahmad/voice/voiceprint.py`) only filters: once it has learnt the owner's voice it drops other voices, after a hotkey press too (owner
  decision, 2026-12-13), and verifies nobody. "Stop" is never filtered.

| Command | Phrasings | Loosens |
|---|---|---|
| halt | stop everything, stop all, halt everything, emergency stop | no |
| resume after halt | carry on, resume, start again, you can carry on | yes |
| pause autonomy | pause autonomy, don't do anything on your own, stop doing things on your own | no |
| resume autonomy | resume autonomy, you can do things on your own (again) | yes |
| start fresh | start fresh, start over, new conversation, forget this conversation | no |
| status | are you there, status, are you stopped | no |
| read the laptop lessons | what have you learnt/learned | no |
| forget the laptop lessons | forget what/everything you('ve/have) learnt/learned | no |
| read rules | what are my rules, what are your rules, read me my rules | no |
| what's waiting | what's waiting (for me), is anything waiting (for me), any approvals | no |
| recap | what did you do today, what have you done today, recap, give me a recap | no |
| undo | undo that, undo, cancel that, take that back | no (the inverse goes through the gate) |
| always ask about X | always ask me about/before X, always check with me about/before X | no |
| just do X | (you can) just do/handle X (yourself), stop asking me about/before X, you can do/handle X yourself | yes |
| approval reply: yes | yes, yeah, yep, yup, okay, ok, sure, yes/yeah/okay do it, (just) do it, go ahead, confirm | yes |
| approval reply: no | no, nope, no thanks, don't, don't do it, no don't, leave it, not now, cancel that, cancel it | no |
| force a brain | use Claude (for this), ask Claude, use NIM, do it locally, keep it local (at the start or the end of the request, but not after "and", "to" and the like, which make it part of the request; the local ones anywhere) | no |
| owner's name | my name is X, my name's X, remember (that) my name is X | needs a verified speaker |
| forget the name | forget my name | no |
| keep a fact about the owner | remember (that) I …, remember (that) my … | needs a verified speaker |
| read the facts back | what do you know about me | needs a verified speaker |
| forget the facts | forget everything about me, forget what I told you | no |

- **The owner's name** (owner decision, 2026-12-13): one to five words of letters, 40 characters at most, are kept in core's database
  and added to the chat and planner system prompts, so the name goes to whichever model answers, NIM and Claude
  included. The audit log records only that it was saved or forgotten. Forgetting also starts a fresh chat.
- **Facts about the owner.** Kept in the core's state, at most 30 of 160 characters; passwords, PINs and long numbers
  are refused, and something to be done ("I have to ...", "tomorrow") is pointed to reminders instead. They are added to the chat prompt at the laptop, whichever model answers: never to the planners, and
  never for a text or a call. A reply written with them is private, so no later text or call sees it. The audit log records only saved, cleared or refused.
- **Brain override** is removed from the utterance and passed to the router with the rest.
- **Approval replies** count only while Ahmad has just asked something: an approval (inline, or from "what's
  waiting") or a learning offer. Any other turn closes the question, "show the dashboard" included (the server
  answers it itself, but it still closes the question, after a line sent just before it has had its turn, so a
  "yes" right before it still answers; a queued approval stays queued). Elsewhere "yes" and "no"
  pass through to the brains. A "yes" heard without a verified speaker is refused with "press the key and say yes",
  and the question stays open; "no" works from any turn. "What's waiting" goes through items one at a time, oldest first.
- **Rule commands.** X is matched against an alias list per policy kind, such as "newsletters" →
  `organise.newsletter`. An unknown X gets "I don't know what that covers yet", and no rule is saved. "Always ask"
  works from any turn. "Just do X" needs a verified speaker, and for a floored kind it is refused with the reason.
  "It", "that" and "this" are never X, so "just do it" stays an approval reply. "Just do/handle X" with an unknown
  X is an ordinary request ("just do the maths for me"), so it passes through to skills and the brains.
- **Reminders and timers** (parsed in `ahmad/skills.py`). Once, or every day, every weekday or one
  day of the week. A time for today or
  tomorrow, a duration ("in 48 hours"), or a day or date: a weekday, "next Monday", "3 January", "on the 5th",
  "the day after tomorrow", "in 3 days", "in two weeks". A day with no clock time is 9 in the morning, and the
  answer says so; a day or date is read back with its weekday, date and time. A weekday is the next one to come
  (today's own name is a week from today unless a later time today is said). "Next Friday" that could be either of
  two Fridays is refused, with both dates. A date past this year means next year; one that does not exist or is more than 366
  days off is refused. What says when is read from the two ends of the sentence, and if it can be read two ways
  nothing is set. A few mishearings of day names ("fry day", "wensday") are read as the day where a day says when.
  A repeat is read as if it said "tomorrow", so its time means what it does for any one day ("every weekday at 8" is
  8 in the morning). Only clear wordings are taken, since a wrong repeat comes back day after day: what follows a day
  and time said first starts with "to", no second time may be left in the task, and a repeat at the end of a sentence
  that has its time at the start, or a clause in its task, is asked about. Any other repeat, one with a first or last day or an exception, a weekend or "next week" that says
  when gets a fixed refusal; so does a time over a year.
  A call at a set time ("call me at 7", "wake me up at 6 30") is read the same way (SPEC-calls.md, section 3.3).
  "Cancel my timers" and "cancel my reminders" each cancel only their own kind; the
  singular cancels only when there is exactly one. "Cancel my reminder to X" and "stop reminding me to X"
  cancel the one whose text has all those words, and that repeats on the days named, if any; if several differ they are listed and none is cancelled.
  The same words at two times count as several, unless the time was said too ("to X at 9 pm"), or "reminders", or "stop reminding me". "Undo that"
  brings back what was cancelled, if still to come; a repeat comes back at its next time.
  Answers held for the laptop are neither.
- **Replies** are short plain-English sentences, such as "Okay, I've stopped everything."

## Success criteria (implemented and tested)
1. Every phrasing in the table has its own test.
2. The kill switch halts within 100 ms while every brain is mocked as hanging or failing, and no brain is called.
3. The kill switch fires mid-sentence. No other command does: "can you resume the download" passes through.
4. Every loosening command is refused without a verified speaker, and nothing changes. Every tightening command
   still works.
5. A follow-up turn sent as unverified can't resume after a halt, approve anything, accept a learning offer, or
   loosen a rule.
6. "Cancel that" answers an open question before it undoes anything.

## Next
- "Change it to …" as an approval reply, once an action has something to change.

## Boundaries
- Always: all phrasings live in one table in code, so adding one is a one-line change plus its test.
- Ask first: removing a kill-switch phrasing.
- Never: call a brain or the network from this module.

## Out of scope (deferred)
- Voice settings ("speak faster"), wake sensitivity.
- Learning new phrasings automatically.
