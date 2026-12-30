# Laree: marketing, HR and operations

Owner, 2026-12-26: "ahmad needs to have very in depth knowledge of my laree project and should act as my marketing, hr
and operations team".

## What it is
One path in `Assistant.hear` (`_laree`) and one module, `ahmad/laree.py`. One prompt holds the three jobs: a request
often needs more than one of them, and all three need the same facts.

## When it answers
- The request names Laree. Speech recognition also writes it as "Larry", "Lari" or "Laurie"; the prompt answers
  normally when it really was somebody else, also when the documents cannot be fetched.
- It names a team: "my HR", "the marketing team". These are never handed to laptop control, but "play Larry June" can be. A bare "marketing" or
  "operations" can be a folder, so there the laptop check goes first.
- It comes within ten minutes of such an answer and is not for the laptop ("make it shorter").
- Skills, stop, rules, and requests that clearly open or change something on the laptop still go first.

## What he knows
- Every `.md` file on `main` of the public repository `kidriqrif/laree`, from GitHub's zip, once a day. One copy is
  kept in `ahmad_home`, so it works after a restart without internet. The code itself is not read.
- PRODUCT.md and the start of the README always go to the model. Of the rest, SQLite's full-text search picks the
  sections that fit, up to 30,000 characters.
- The live state: the last run of each automatic job, the two sites, the count of open issues and the latest commit
  titles. Never the text of an issue, which a stranger can write.
- `about.md` in the drafts folder: what the owner wrote there, or told him to keep (`laree.to_keep`; saved with a date
  through the same gate and undo as a note). He keeps one only when told to ("remember for Laree that ..."): a bare "for
  Laree, the price is ten" is answered, since no pattern tells it from a request. It is private: an answer that saw it is marked so, and a
  text from a phone the owner has limited never gets it. When Ahmad is not sure who speaks, he also leaves out the earlier answers that saw it, on every route.
  One not heard on a call is not said at the laptop: Ahmad texts it to a trusted phone, and otherwise asks the owner to press the key and ask what it was.
  It goes along only when the request itself names Laree or "my HR": a person called Larry, "operations" alone or a
  follow-up is not enough. A follow-up still has the earlier answer.
- For ten minutes after an answer about Laree, the judge is asked whether a request goes on with that talk or is a job
  for the laptop, also for "open ...". When it does not answer, the wording decides (`assistant.LAREE_PROMPT`).
- Laree's totals, when `LAREE_TOTALS_KEY` is set: counts from its `owner_totals` function, which has a key of its own and
  can return nothing else. They are as private as `about.md`.
- The allowed and forbidden claims of the video brief, if there is one. They count as public, since they shape what gets
  published: a text gets them too. Anything private belongs in `about.md`.

The material goes in the message, not in the system prompt: that one is a command-line argument to `claude.exe`, and
Windows limits it to about 32,000 characters.

## What he does with it
He says up to three sentences. Anything written goes below a marker line and into a file in `ahmad_work\laree`, and into
the reply when the request was a text. The morning brief names what is failing, and
apart from that what could not be checked. A voice at the laptop that may not be the owner's gets no file.

## The week's plan
Once a week, in the hours of the morning brief, on the first weekday the owner asks something
(`nudges.plan_due`). It gets last week's plan as the file is then, so the owner's own changes to it count. At the laptop he
only says that it is ready: it may repeat the owner's notes, and anybody can be there. The owner presses the
key to ask, and the file goes along like `about.md`; it is not in the history. When no model answers or it cannot be
saved, it is tried again after a quarter of an hour. None is written after a stop or while autonomy is paused, and one
that is being written then, or when the plan is turned off, is dropped. Anybody at the laptop may turn the plan off; only
the owner (the key, a call or their own chat) turns it on, because it sends their notes to an online model.

## Angles for videos
"Suggest a video angle" asks for one new angle, given the ones in the brief, how each does (`videos.results`) and the
last 20 turned down. The answer must be one plain line without digits or markup. It always asks first, whatever rule the
owner has set: videos made from it go public. After the yes it is added to the `## Angles` list of `brief.md`, and no other
byte of the file changes. The yes counts only for the brief as it was: when anything he uses from it but
the list of angles has changed, or it is about another product, it is refused, and so is taking the angle out again.
"Undo that" looks only in the list of angles, and needs the owner like keeping a decision does.

## Videos on request

"Start making promo videos for Laree, aimed at a global audience" goes to the video factory (SPEC-uploads.md, section 7), not
to the one who drafts for Laree. Without a brief, or with a new wish, he writes `brief.md` from Laree's public documents, never
from the owner's own notes. `laree.check_brief` writes it out again from its parts: only Laree's own two addresses, plain lines,
and no number that the documents or the request do not hold. All that the videos may claim is told with the question, whatever
rule the owner has set, and nothing is saved before the yes. "Undo that" brings the old brief back; with none before, it stops the
videos. "Stop making videos" also puts down a video that is being made; it goes on when they are turned on again. Starting
them needs the owner like keeping a decision does. A brief about another product is left alone.

Apart from those videos he drafts only. Posting, sending, hiring and changing Laree itself are not part of this.
