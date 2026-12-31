# Spec: calendar, read-only

Built from the owner's plan, calendar part only. Code: `ahmad/agenda.py`.

## What the owner can ask
- "What's on my calendar today / tomorrow / this week / on Friday", "what do I have tomorrow", "am I free
  tomorrow", "what's on tomorrow". "This week" is today to Sunday; a weekday is the next one, today included.
- "When's my next meeting" or "what's my next event": the next one to start, within 60 days. A meeting has a
  time of day; an event may be all day.

Times in the laptop's time zone, and titles. At most 5 are said, then how many more. Not in this version: adding
events, nudges, the morning brief.

## Rules
- Kind `read.calendar`, level 1. `ahmadctl request` refuses it.
- A verified speaker at the laptop, or a phone call with the owner. A text is answered at the laptop.
- No model sees any of it, with one exception since 2026-12-31: when the owner asks their chief of staff or meeting
  strategist (SPEC-agents.md), Claude gets the same sentences about today and tomorrow that he would say aloud. The chat history keeps only "I looked at your calendar and told you the result."
- The address (`GOOGLE_CALENDAR_ICS_URL`), titles and server text go into no log, audit row or error text.
- Only `https://calendar.google.com`, no redirects, 10 seconds, 10 MB. Over that, or not a whole calendar, is
  "unreadable", never "nothing on".
- Parsed with `recurring-ical-events` in a child process that is killed after 45 seconds (a made-up 3.6 MB calendar of 8000 events took 12
  seconds on the laptop). So one invite with a rule
  that repeats every second can make the calendar unreadable, but cannot hang core.
- Cancelled events are left out. Declined invitations are not told apart.
