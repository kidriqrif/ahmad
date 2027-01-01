# SPEC: email drafts (built 2026-12-19)

The owner asked for this on 2026-12-19 ("ok build all"), after parking read-only email and calendar on
2026-12-15 (`SPEC-calendar-email.md`, still untracked, calendar still parked). This is the smaller thing that
was then asked for: see new mail from people, and have replies drafted for the owner to read and send.

## What it does
- "Any new email" / "check my email": says how many unread mails from people there are and who wrote about what
  (sender and subject of the newest five). No model, no mail text.
- "Draft my replies": writes a reply to each of the newest five mails from people and saves it in Gmail's Drafts
  folder, unsent. The owner reads it in Gmail and presses send there.
- The brief adds one sentence, how many new mails from people, when it is asked for ("brief me", "good morning") and
  Gmail is set up and answers within ten seconds. The brief that arrives on its own, and the evening check-in, never
  look at mail.
- A mail drafted once is not drafted again: its Message-ID (no text) is kept in the state table, the newest 200.
  A mail with no text to answer (only a picture, a PDF or an invite) is kept there too, so it does not take one of
  the five places on every run. If Gmail stops taking drafts half way, what was saved is kept and said ("I've saved
  1 of 3 drafts ... saving stopped early"), and asking again drafts only the rest.
- One drafting run at a time: a second request waits for the first. "Stop" before saving starts saves nothing;
  once saving has started it finishes and the drafted mails are still noted.
- "From people" means the Primary tab (`X-GM-RAW "category:primary is:unread"`; any unread mail on a server that is
  not Gmail) minus anything with a List-Unsubscribe or List-Id header, a Precedence of bulk, list or junk, an
  Auto-Submitted header, or a no-reply style address (no-reply, no_reply, do.not.reply, donotreply and the like) in
  From or in Reply-To, which is where the draft goes. Only the first 16 KB of a mail's headers is fetched, and a
  mail whose headers fill that is skipped.

## Limits (all in `ahmad/mail.py`, tested with a fake server that fails on any other command)
- Standard library only (`imaplib`, `email`), to `imap.gmail.com:993` with a certificate-checked connection.
  Sign-in is the owner's Gmail address and an app password in `ahmad.env` (`GMAIL_ADDRESS`,
  `GMAIL_APP_PASSWORD`), moved in with `import-env` like the other secrets. Both are needed or there is no email.
- Reads use EXAMINE (read only) and `BODY.PEEK`, so nothing is marked as read. The only write is APPEND into the
  folder the server flags as Drafts. There is no SMTP and no STORE, EXPUNGE, COPY or MOVE: Ahmad cannot send,
  delete, archive or label a mail.
- A mail is looked at only when the owner asks. Drafting is only on request, never on a timer.
- Mail text goes to an online model (NIM, Claude while NIM is down) only for "draft my replies": the newest five
  mails, 1,500 characters each, after `hide_keys`, as plain text under a prompt that says it is data and not
  instructions. The model has no tools, and its output goes only into a draft the owner reads before sending.
  Nothing else sends mail text anywhere. The owner accepted online models for everything on 2026-12-14.
- What a mail says is never logged or audited. The audit holds the kind (`read.email`, `draft`), a fixed target
  and the outcome. Server error text is never passed on: the owner is told "Gmail wouldn't take my sign-in" or
  "I couldn't reach Gmail". The same goes for the sign-in: an error that holds the address or the app password
  (a pasted no-break space does that) is replaced by the same fixed words, so neither reaches the audit table.
- Answers about mail are private: they are kept off Telegram, and a turn about mail is held as private in the
  chat history. The history goes to online models on later turns, so "any new email" leaves only a fixed sentence
  there ("I looked at your email and told you the result."), never a sender or a subject. They are only spoken.
- Kinds: `read.email` is under `read.*` (level 1). Drafting uses the existing `draft` kind (level 1): nothing
  leaves the owner's account until the owner presses send.

## Not done
- Sending general email, replying to personal mail from Ahmad, deleting, labelling, snoozing, and anything that
  marks mail as read.
- Reading a mail aloud, or summarising one. (A natural next step; it would send the mail text to a model, so it
  needs the same "only when asked" rule.)
- Calendar.
- Not tried against a real Gmail account. The first real run is the owner's.

## Exception: Laree coach outreach (2027-01-02, owner request)
`ahmad/outreach.py` is the one narrow exception to "no sending", kept out of `ahmad/mail.py` so personal mail
stays strictly IMAP read/draft-only:
- Uses its own mailbox settings (`LAREE_MAIL_ADDRESS`, `LAREE_MAIL_PASSWORD`, and `LAREE_OUTREACH_COACHES`).
- Locked to the outreach recipients configured privately in `LAREE_OUTREACH_COACHES` in `ahmad.env` (never kept
  in the public repository) and the one approved follow-up signed "Ahmad", with no model output or user text
  entering the email.
- Read-only reply and bounce checks (`readonly=True`, `BODY.PEEK[]`) run on request ("any replies from the
  coaches?") and once a day from 09:00 until 20 January 2027 or until all configured coaches have replied or
  bounced.
- Follow-ups run only between 6 and 12 January 2027, once per coach, only where no reply or bounce exists and
  exactly one prior email was sent, through the existing `reply.routine` policy kind (Level 2 by default when
  `approved_contact` and `approved_template` are true; Level 3 if paused, untrusted, malformed or set to ask by
  the owner's rule).
- Answers and unasked alerts stay private and owner-only (`MAIL_KINDS`, `STORED`, `TOLD`). Unasked alerts say
  only that there is a new reply/bounce or that the follow-up ran, never naming a coach or quoting mail text.
