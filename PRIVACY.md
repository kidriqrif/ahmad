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

## Stopping it

The owner can remove access at any time at https://myaccount.google.com/permissions, or by deleting the
three `GOOGLE_CALENDAR_` lines from Ahmad's settings.
