"""Gmail over IMAP, standard library only.

Ahmad reads with EXAMINE and BODY.PEEK, so nothing is marked as read, and writes only with APPEND into the
Drafts folder. There is no SMTP here and nothing that stores flags, expunges, copies or moves: Ahmad cannot
send, delete, archive or label a mail. The owner reads a draft in Gmail and presses send there.

What a mail says never goes into a log or the audit table, and no error text from the server is passed on
(it can name an address). The same goes for the sign-in: an error that holds the address or the app password
is never passed on either.
"""

from __future__ import annotations

import contextlib
import imaplib
import re
import ssl
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from email import errors, message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr

HOST, PORT, TIMEOUT = "imap.gmail.com", 993, 20
# People write to you in the Primary tab; the rest (promotions, social, updates) is mostly machines.
# `shortcut:` X-GM-RAW is Gmail only, so a mailbox elsewhere falls back to every unread mail.
PRIMARY = '"category:primary is:unread"'
SCAN = 50  # the newest unread mails looked at; more than this is said as "at least"
BODY_BYTES = 30_000  # all that is fetched of one mail
BODY_CHARS = 1500  # all that is passed on to a model
# all that is fetched of one mail's headers: people's are far shorter, and a long one is slow to parse
HEADER_BYTES = 16_384
FIELDS = "FROM SUBJECT MESSAGE-ID REFERENCES REPLY-TO LIST-UNSUBSCRIBE LIST-ID PRECEDENCE AUTO-SUBMITTED"
HEADERS = f"(UID BODY.PEEK[HEADER.FIELDS ({FIELDS})]<0.{HEADER_BYTES}>)"
# no-reply, no_reply, noreply, do.not.reply, donotreply, dont-reply and the like, and other machines
_MACHINE = re.compile(
    r"(?:no|do[-_.]?not|dont)[-_.]?reply|mailer-daemon|postmaster|notifications?@|bounce", re.I
)
# The default policy folds lines at 78 characters, which turns a long Message-ID in In-Reply-To or References
# into an encoded word that Gmail will not thread on. 998 is the most the mail standard allows.
_DRAFT_POLICY = policy.default.clone(max_line_length=998)
_TAG = re.compile(r"<(?:script|style).*?</(?:script|style)>|<[^>]+>", re.I | re.S)
_UID = re.compile(rb"UID (\d+)")
_FOLDER = re.compile(rb'^\(([^)]*)\) (?:"[^"]*"|NIL) (.+)$')


HALF = "Gmail gave me only part of your mail, so I stopped. Ask me again in a bit."


class MailError(Exception):
    """Said to the owner as it is, so it holds no server text."""


@dataclass
class Letter:
    uid: str
    sender: str  # the name as shown, else the address
    address: str  # where a reply goes
    subject: str
    message_id: str = ""
    references: str = ""
    body: str = ""

    @property
    def key(self) -> str:
        """What says this mail has been answered already."""
        return self.message_id or f"uid:{self.uid}"


def _line(text: object, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def automated(msg) -> bool:
    """A mail sent by a list or a machine, by its headers: not a person writing to the owner. (The addresses
    are tested in _letter.)"""
    if msg["List-Unsubscribe"] or msg["List-Id"]:
        return True
    if str(msg["Precedence"] or "").strip().lower() in {"bulk", "list", "junk"}:
        return True
    return str(msg["Auto-Submitted"] or "no").strip().lower() != "no"


def _letter(uid: str, raw: bytes) -> Letter | None:
    """One mail from people, or None. Headers are written by strangers: whatever is wrong with them, that one
    mail is skipped and the rest are still looked at."""
    try:
        if len(raw) >= HEADER_BYTES:  # the fetch stopped there: it is not a person's, and it is slow to parse
            return None
        msg = message_from_bytes(raw, policy=policy.default)
        if automated(msg):
            return None
        name, address = parseaddr(str(msg["From"] or ""))
        reply_to = parseaddr(str(msg["Reply-To"] or ""))[1] or address
        # the draft goes to Reply-To, so a machine there counts as much as one in From
        if "@" not in reply_to or _MACHINE.search(address) or _MACHINE.search(reply_to):
            return None
        return Letter(
            uid,
            _line(name or address, 60),
            reply_to,
            _line(msg["Subject"], 100) or "(no subject)",
            _line(msg["Message-ID"], 200),
            _line(msg["References"], 600),
        )
    except Exception:
        return None


def _text(raw: bytes) -> str:
    """What a mail says, plain text, without quoted replies. A cut-off mail gives what there is."""
    try:
        part = message_from_bytes(raw, policy=policy.default).get_body(preferencelist=("plain", "html"))
        if part is None:  # only an image, a PDF or a calendar invite
            return ""
        text = part.get_content()
    except Exception:  # an unknown character set, a mail cut off half way, anything a stranger can write
        return ""
    if part.get_content_type() == "text/html":
        text = _TAG.sub(" ", text)
    kept = [x.strip() for x in text.splitlines() if not x.lstrip().startswith(">")]
    return _line(" ".join(kept), BODY_CHARS)


def _told(raw: bytes, sent: bool) -> str:
    """One mail as text for a model."""
    try:
        msg = message_from_bytes(raw, policy=policy.default)
        who, when, what = (_line(msg[k], 200) for k in ("To" if sent else "From", "Date", "Subject"))
    except Exception:  # headers are written by strangers
        who = when = what = "(unreadable)"
    return (
        f"{'Sent by the owner to' if sent else 'From'}: {who}\nDate: {when}\nSubject: {what}\n\n{_text(raw)}"
    )


def _draft(sender: str, letter: Letter, text: str) -> bytes | None:
    """The reply as it is saved, or None when the mail library will not write it (a line break in a header,
    text it cannot encode)."""
    reply = EmailMessage(policy=_DRAFT_POLICY)
    subject = letter.subject if letter.subject.lower().startswith("re:") else "Re: " + letter.subject
    try:
        reply["From"], reply["To"], reply["Subject"] = sender, letter.address, subject
        if letter.message_id:
            reply["In-Reply-To"] = letter.message_id
            reply["References"] = _line(f"{letter.references} {letter.message_id}", 800)
        reply.set_content(text)
        return reply.as_bytes()
    except (ValueError, errors.MessageError):  # an address or id it will not write, text it cannot encode
        return None


class Mail:
    def __init__(self, address: str, password: str, connect: Callable[..., imaplib.IMAP4] | None = None):
        self.address, self.password = address.strip(), password.replace(" ", "")  # Google shows it spaced
        self.connect = connect or imaplib.IMAP4_SSL

    @contextlib.contextmanager
    def session(self) -> Iterator[imaplib.IMAP4]:
        try:
            imap = self.connect(HOST, PORT, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)
        except (OSError, imaplib.IMAP4.error):
            raise MailError("I couldn't reach Gmail just now.") from None
        # A character that cannot be sent (a no-break space pasted in) gives a UnicodeError that holds the
        # whole quoted password, and the server's words can name the address: say neither, drop the cause.
        try:
            imap.login(self.address, self.password)
        except (imaplib.IMAP4.error, UnicodeError, OSError):
            with contextlib.suppress(Exception):
                imap.logout()
            raise MailError("Gmail wouldn't take my sign-in. The app password may be wrong.") from None
        try:
            yield imap
        except (imaplib.IMAP4.error, OSError, UnicodeError):
            raise MailError("Gmail stopped answering me.") from None
        finally:
            with contextlib.suppress(Exception):
                imap.logout()

    def inbox(
        self, limit: int, bodies: bool = False, skip: frozenset[str] = frozenset()
    ) -> tuple[int, bool, list[Letter]]:
        """(how many unread mails are from people, whether there are more than were looked at, the newest
        `limit` of them that are not in `skip`). Nothing is marked as read."""
        with self.session() as imap:
            if imap.select("INBOX", readonly=True)[0] != "OK":
                raise MailError("I couldn't open your inbox.")
            try:
                typ, found = imap.uid("SEARCH", "X-GM-RAW", PRIMARY)
                if typ != "OK":
                    raise imaplib.IMAP4.error
            except imaplib.IMAP4.error:
                typ, found = imap.uid("SEARCH", None, "UNSEEN")
            uids = (found[0] or b"").split() if typ == "OK" else []
            people = self._people(imap, uids)
            shown = [x for x in people if x.key not in skip][:limit]
            for letter in shown if bodies else ():
                typ, rows = imap.uid("FETCH", letter.uid, f"(BODY.PEEK[]<0.{BODY_BYTES}>)")
                if typ == "OK" and rows and isinstance(rows[0], tuple):
                    letter.body = _text(rows[0][1])
                else:  # Gmail failed this once: leave it out, so it is not taken for a mail with no text
                    shown = [x for x in shown if x is not letter]
            return len(people), len(uids) > SCAN, shown

    def _people(self, imap: imaplib.IMAP4, uids: list[bytes], sure: bool = False) -> list[Letter]:
        """Those of the newest SCAN mails that are from people, the newest first, without what they say.
        `sure`: a look that failed is an error, not an empty inbox."""
        newest = [u.decode() for u in uids[-SCAN:]][::-1]
        people = []
        if newest:
            typ, rows = imap.uid("FETCH", ",".join(newest), HEADERS)
            if sure and typ != "OK":
                raise MailError(HALF)
            got = []  # [uid, headers]; the server may put the uid after the headers
            for row in rows if typ == "OK" else []:
                if isinstance(row, tuple):
                    m = _UID.search(row[0])
                    got.append([m[1].decode() if m else None, row[1]])
                elif isinstance(row, bytes) and got and got[-1][0] is None and (m := _UID.search(row)):
                    got[-1][0] = m[1].decode()
            seen = {u: raw for u, raw in got if u}
            people = [x for u in newest if u in seen and (x := _letter(u, seen[u]))]
        return people

    def recent(self, days: int, limit: int) -> tuple[list[str], bool]:
        """The newest mails from people and the newest sent ones, `limit` of each, of the last `days` days, as
        text for a model, and whether there were more. A failed look is a MailError. Nothing is marked."""
        month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
        first = date.today() - timedelta(days=days)
        since = f"{first.day:02}-{month[first.month - 1]}-{first.year}"
        out, more = [], False
        with self.session() as imap:
            for folder, sent in (("INBOX", False), (self.folder(imap, b"\\Sent", "Sent Mail"), True)):
                if imap.select(folder, readonly=True)[0] != "OK":
                    raise MailError("I couldn't open your mail.")
                typ, found = imap.uid("SEARCH", None, "SINCE", since)
                if typ != "OK":
                    raise MailError("Gmail wouldn't search your mail just now.")
                uids = (found[0] or b"").split()
                newest = [u.decode() for u in reversed(uids)] if sent else []
                while uids and not sent and len(newest) <= limit:  # past any number of newsletters
                    newest += [x.uid for x in self._people(imap, uids[-SCAN:], sure=True)]
                    uids = uids[:-SCAN]
                more = more or len(newest) > limit
                for uid in newest[:limit]:
                    typ, rows = imap.uid("FETCH", uid, f"(BODY.PEEK[]<0.{BODY_BYTES}>)")
                    if typ != "OK" or not rows or not isinstance(rows[0], tuple):
                        raise MailError(HALF)
                    out.append(_told(rows[0][1], sent))
        return out, more

    def save_drafts(self, drafts: list[tuple[Letter, str]]) -> tuple[list[str], list[str], bool]:
        """Put each reply in the Drafts folder, unsent. Returns the keys of the mails now answered, the keys
        of mails that cannot be answered at all (a header the mail library will not write), and whether Gmail
        stopped taking drafts half way. Then the rest are not saved, and the caller still gets what was, so
        that it is not drafted again."""
        saved, unwritable, stopped = [], [], False
        with self.session() as imap:
            folder = self.folder(imap)
            for letter, text in drafts:
                raw = _draft(self.address, letter, text)
                if raw is None:
                    unwritable.append(letter.key)
                    continue
                try:
                    typ = imap.append(folder, "\\Draft", time.time(), raw)[0]
                except (
                    imaplib.IMAP4.error,
                    OSError,
                ):  # a dropped connection: the rest would fail the same way
                    stopped = True
                    break
                if typ == "OK":  # Gmail refusing one draft is not the end of the others
                    saved.append(letter.key)
        return saved, unwritable, stopped

    @staticmethod
    def folder(imap: imaplib.IMAP4, flag: bytes = b"\\Drafts", usual: str = "Drafts") -> str:
        """The Drafts folder, or another by its flag, as the server names it (it is translated for some
        accounts), quoted."""
        typ, rows = imap.list()
        for row in rows if typ == "OK" else []:
            m = _FOLDER.match(row) if isinstance(row, bytes) else None
            if m and flag in m[1].split():
                name = m[2].decode("ascii", "replace").strip()
                return name if name.startswith('"') else f'"{name}"'
        return f'"[Gmail]/{usual}"'
