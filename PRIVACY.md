# Privacy

Ahmad is a personal assistant that runs on one person's own computer and is used only by that person.
It has no website, no accounts for other people, and no server of its own.

## Who gets what

Each of these is reached only for what is in the table, over an encrypted connection. Ahmad reaches the search
program without one, because it is on this computer; if the settings name one elsewhere, use an `https` address.

| Who | What they get | When |
|---|---|---|
| NVIDIA | the request and the talk before it; with it the time and place, the owner's name, what the owner asked Ahmad to remember, how Ahmad was told to behave, and what laptop this is; for a laptop job what is on the screen, the Android phone's too when he works that, the titles of open windows, text it reads from files and the clipboard, what a program it runs prints, and what earlier jobs taught Ahmad; for "draft my replies" the newest mails; for Laree what the section "Laree" lists; for videos the owner's video brief, and the words and picture ideas made from it | most requests |
| Anthropic (Claude) | the same, except for making videos | complex requests, "use Claude", Laree questions, video ideas, the weekly plan, and whenever NVIDIA does not answer or its answer to a laptop job cannot be used |
| Anthropic (Claude), for one of the owner's 20 agents | the request and the files in that agent's folder, also those sent to it on Telegram (keys are hidden in text, but scanned pages and photos go as they are); for all but two what the owner wrote in `profile.md`; for some also recent mail received and sent, today's and tomorrow's calendar, reminders, to-dos, notes, or the talk before it (`spec/SPEC-agents.md` says which) | the owner asks an agent by name, or it runs on its schedule. Two do from the start, until the owner turns them off: the chief of staff every weekday at 8:00 (mail, calendar, reminders, to-dos, notes) and the promise keeper every weekday at 17:00 (mail, reminders, to-dos, notes) |
| Websites and a search engine, through Claude | the search words, and for two agents the address of a page. Those two never see mail, calendar or `profile.md` | the owner asks an agent that searches the web, or it runs on its schedule |
| Search engines | the search words, sent by a search program on this computer; what they find then goes to NVIDIA or Anthropic with the question | a web search |
| Google Search, and any website Ahmad opens in Chrome | the address with the search words in it, as if the owner had opened it | a laptop job that needs a website or a web search |
| Telegram | texts, voice notes, files for the agents, what the agents write, and calls between Ahmad and the owner, with whole answers: also private ones, such as mail, calendar, notes and what is on the laptop's screen; reminders, warnings, the morning brief, and alerts with what they are about. Less once the owner limits the phone ("stop controlling the laptop by text"): then private answers stay on the laptop and alerts are a fixed sentence | if the owner sets up the bot or the calls |
| Open-Meteo | the coordinates of the place in the settings | the weather |
| The news feed (the BBC unless changed) | nothing but the request for it | the news |
| Google | see the next section | if the owner connects it |
| Groq | recordings of speech, see "Speech at the computer" | only with a Groq key |
| YouTube, Facebook, Instagram, TikTok | the finished video with its title and description | only a platform the owner has switched on |
| GitHub | nothing the owner said, see "Laree" | questions about Laree, the morning brief, video ideas and the weekly plan |
| Vercel (Laree's live app) | nothing the owner said, only the request for the page | the same as GitHub |
| Supabase (Laree's database) | the key for the totals, nothing the owner said | only with that key: questions that name Laree or a team of his, and the weekly plan |
| GitHub, Hugging Face and the Python package index | nothing but the request for the file | installing or updating Ahmad |

NVIDIA, Anthropic and the others keep what they get under their own terms.

## What it reads from Google

If the owner connects Google Calendar, Ahmad asks Google one question: whether the owner is busy in the
next minute. It uses the scope `https://www.googleapis.com/auth/calendar.freebusy`, which returns busy
or free only. That sign-in cannot read event titles, attendees, places or notes, and it cannot change anything.

Separately, if the owner gives Ahmad the calendar's secret iCal address, Ahmad downloads the calendar from
Google when the owner asks what is on it, or an agent that needs it runs, and says the times and titles. It can only read. No AI model is
sent any of it, unless one of the agents that need it runs, when asked or on its schedule (below: "What it shares"), and it is not logged. The answer is spoken at the computer or on a call with the owner, or
sent to the owner as a Telegram text; on a phone the owner has limited, an answer to a text stays on the computer.

If the owner connects YouTube, a separate sign-in lets Ahmad upload videos to the owner's channel and read how they do.
If the owner gives an app password for Gmail, Ahmad reads the inbox when asked, and for some agents, also when they run on their schedule, the sent mail too. He never sends, moves or deletes a mail:
a reply he writes is saved unsent in the owner's Gmail Drafts.

## What it keeps

The sign-in details Google gives back are stored on the owner's own computer, in a file that only the
account running Ahmad can read. They are never sent anywhere except to Google.

An answer kept for the owner at the computer (one to a text, or one not heard on a call), event titles included,
is stored in Ahmad's own database there. So is what Telegram did not take for a phone that is not limited, until it is sent.

The audit log in that database is never erased. It holds what kind of thing was done, when, how it ended and often its
target, such as a program or a place. The version of 2026-12-29 and later ones leave out the words
of a web search Ahmad does himself. Of an address opened on the laptop they leave out only what follows the first `?` or `#`,
where most search pages have the words; words in the rest of the address stay. Rows written before that version was
installed stay, and going back to an older one writes the words again. The title of a window he switches to or closes,
the label of a button, link or field he uses, and the name of a file he works with are kept, and any of them can show a
search or other private words.

## What it shares

Of the calendar: when the owner's chief of staff or meeting strategist runs, asked or on its schedule, the times and titles of today and
tomorrow go to Claude. Otherwise nothing. Ahmad does not sell or share calendar information, and no event is logged. Only when he does not ring
the owner because the calendar says busy does the audit log keep that, with the time. When the owner asks for it
on a call or by text, it goes to the owner through Telegram, which carries that audio or text.

## Speech at the computer

Speech becomes text on the owner's computer. If the owner adds a Groq key, recordings of what is said to Ahmad also go
to Groq (groq.com), with a fixed list of names Ahmad knows, to be turned into text more accurately. Once Ahmad has
learnt the owner's voice, only a recording that matches it is sent; before that, anyone who presses the key is
sent. "Stop everything", "keep it local", a yes or no, "carry on", "undo that", a rule, your name, "remember that I" or "remember that my", a request to be called, a decision to keep for Laree, the fixed questions Ahmad answers from email or the calendar himself (such as "any new email" or "what's on today"; one worded differently is sent), and turning the wake word on or
off are not sent if the laptop made them out. Groq says it does not
keep recordings by default, but may log them for up to 30 days to look into faults or abuse, unless Zero Data Retention
is switched on in its console. Ahmad keeps no recording.

## Phone calls (only if the owner turns on two-way calls)

If the owner turns on two-way calls (`AHMAD_CALLS=1`), Ahmad speaks answers out loud on a Telegram call to the owner
and listens to the owner's replies. Speech is turned into text, and text into speech, on the owner's computer. The
text of what the owner says then goes to the same online models as any other request. A private answer given on a
call, except from the calendar, can go to them again with a later question of that call or one at the computer. Anyone near the owner's phone
can hear what Ahmad says, and Telegram carries the call audio. That includes private
things he is asked about, such as notes, reminders, the calendar and what is on the screen. No recording or transcript is
written to disk, to the audit log or to `core.log`. The audit log records the call's start, its answer and its end,
with the length and the number of turns. What a request does (a reminder, a note, a rule, an approval) is stored and
audited like any other request. An answer that cannot be spoken before the call ends goes to the owner's
Telegram chat as a text; it is kept on the laptop as a reminder when the owner has limited the phone or the bot is not set up.

## Laree, the owner's product

When the owner asks about Laree, for the morning brief and for a plan once a week, Ahmad asks GitHub for the public
state of Laree's repository and opens its two public sites. For a question about Laree, a video idea or the
weekly plan it also downloads the public documents, about once a day; while that fails, it tries again. No key and nothing the owner said is sent there.

The question, or last week's plan, the parts of the documents that fit it, and the owner's own `about.md` go to the
online model that answers. `about.md` is used for the weekly plan, which nobody has to ask for ("turn off the weekly
plan" stops it), and otherwise only when Ahmad is sure who asks (the key, a call, or a text from a phone the owner has not limited) and that the question
itself names Laree or a team of his ("my HR"). The answer to such a text goes through Telegram. The plan he wrote
last goes along with such a question on the same terms, since it can repeat those notes. An answer
that used it is not sent along with a later question unless he is sure again, and a written piece goes along whole for
ten minutes only. If the owner sets a key for it, Ahmad also
asks Laree's database for totals (people, sessions, errors), never for a name or a record; they are treated like
`about.md`.

If the owner has a video brief for Laree, what it says videos may and may never claim goes to the model too, also when
the owner texts, because it is there to shape what gets published: keep secrets out of the brief and in `about.md`. For
a video angle, the angles in the brief, how they do, and the ideas that wait for an answer or were turned down go there as well.

What Ahmad writes is kept as a file on the owner's computer when he is sure who asked, and so is the weekly plan.

## Stopping it

The owner can remove access at any time at https://myaccount.google.com/permissions, or by deleting the
`GOOGLE_CALENDAR_` lines from Ahmad's settings. The secret iCal address stops working when the owner
presses "Reset" beside it in the calendar's settings. Removing `GROQ_API_KEY` from `voice.env` and starting the voice
program again keeps speech on the computer.
