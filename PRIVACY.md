# Privacy

Ahmad is a personal assistant that runs on one person's own computer and is used only by that person.
It has no website, no accounts for other people, and no server of its own.

## What it reads from Google

If the owner connects Google Calendar, Ahmad asks Google one question: whether the owner is busy in the
next minute. It uses the scope `https://www.googleapis.com/auth/calendar.freebusy`, which returns busy
or free only. It cannot read event titles, attendees, places or notes, and it cannot change anything.

## What it keeps

The sign-in details Google gives back are stored on the owner's own computer, in a file that only the
account running Ahmad can read. They are never sent anywhere except to Google, to ask the question above.

## What it shares

Nothing. Ahmad does not sell, share or send calendar information to anyone, and it does not log it.

## Phone calls (only if the owner turns on two-way calls)

If the owner turns on two-way calls (`AHMAD_CALLS=1`), Ahmad speaks answers out loud on a Telegram call to the owner
and listens to the owner's replies. Speech is turned into text, and text into speech, on the owner's computer. The
text of what the owner says then goes to the same online models as any other request. Anyone near the owner's phone
can hear what Ahmad says, and Telegram carries the call audio. An answer that looks private (a list of words, notes
and reminders) is not spoken: it is kept on the laptop. The approval question itself is always read out. No recording or transcript is
written to disk, to the audit log or to `core.log`. The audit log records the call's start, its answer and its end,
with the length and the number of turns. What a request does (a reminder, a note, a rule, an approval) is stored and
audited like any other request. An answer that cannot be spoken before the call ends is kept on the laptop as a
reminder, as a text answer is.

## Stopping it

The owner can remove access at any time at https://myaccount.google.com/permissions, or by deleting the
three `GOOGLE_CALENDAR_` lines from Ahmad's settings.
