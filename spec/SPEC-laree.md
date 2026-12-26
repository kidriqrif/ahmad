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
- `about.md` in the drafts folder, if the owner writes one. It is private: an answer that saw it is marked so, and a
  text never gets it. When Ahmad is not sure who speaks, he also leaves out the earlier answers that saw it, on every route.
  One not heard on a call is not said at the laptop: Ahmad asks the owner to press the key and ask what it was.
  It goes along only when the request itself names Laree or "my HR": a person called Larry, "operations" alone or a
  follow-up is not enough. A follow-up still has the earlier answer.
- The allowed and forbidden claims of the video brief, if there is one. They count as public, since they shape what gets
  published: a text gets them too. Anything private belongs in `about.md`.

The material goes in the message, not in the system prompt: that one is a command-line argument to `claude.exe`, and
Windows limits it to about 32,000 characters.

## What he does with it
He says up to three sentences. Anything written goes below a marker line and into a file in `ahmad_work\laree`, and into
the reply when the request was a text. The morning brief names what is failing, and
apart from that what could not be checked. A voice at the laptop that may not be the owner's gets no file.

He drafts only. Posting, sending, hiring and changing Laree itself are not part of this.
