"""Gmail over IMAP, standard library only.

Ahmad reads with EXAMINE and BODY.PEEK, so nothing is marked as read, and writes only with APPEND into the
Drafts folder. There is no SMTP here and nothing that stores flags, expunges, copies or moves: Ahmad cannot
send, delete, archive or label a mail. The owner reads a draft in Gmail and presses send there.

What a mail says never goes into a log or the audit table, and no error text from the server is passed on
(it can name an address).
"""

from __future__ import annotations

import contextlib
import imaplib
import re
import ssl
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr

HOST, PORT, TIMEOUT = "imap.gmail.com", 993, 20
# People write to you in the Primary tab; the rest (promotions, social, updates) is mostly machines.
# `shortcut:` X-GM-RAW is Gmail only, so a mailbox elsewhere falls back to every unread mail.
PRIMARY = '"category:primary is:unread"'
SCAN = 50  # the newest unread mails looked at; more than this is said as "at least"
BODY_BYTES = 30_000  # all that is fetched of one mail
BODY_CHARS = 1500  # all that is passed on to a model
FIELDS = "FROM SUBJECT MESSAGE-ID REFERENCES REPLY-TO LIST-UNSUBSCRIBE LIST-ID PRECEDENCE AUTO-SUBMITTED"
HEADERS = f"(UID BODY.PEEK[HEADER.FIELDS ({FIELDS})])"
_MACHINE = re.compile(r"no-?reply|do-?not-?reply|mailer-daemon|postmaster|notifications?@|bounce", re.I)
_TAG = re.compile(r"<(?:script|style).*?</(?:script|style)>|<[^>]+>", re.I | re.S)
_UID = re.compile(rb"UID (\d+)")
_FOLDER = re.compile(rb'^\(([^)]*)\) (?:"[^"]*"|NIL) (.+)$')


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
    """A mail sent by a list or a machine: not a person writing to the owner."""
    if msg["List-Unsubscribe"] or msg["List-Id"]:
        return True
    if str(msg["Precedence"] or "").strip().lower() in {"bulk", "list", "junk"}:
        return True
    if str(msg["Auto-Submitted"] or "no").strip().lower() != "no":
        return True
    return bool(_MACHINE.search(parseaddr(str(msg["From"] or ""))[1]))


def _letter(uid: str, raw: bytes) -> Letter | None:
    """One mail from people, or None. Headers are written by strangers: whatever is wrong with them, that one
    mail is skipped and the rest are still looked at."""
    try:
        msg = message_from_bytes(raw, policy=policy.default)
        if automated(msg):
            return None
        name, address = parseaddr(str(msg["From"] or ""))
        reply_to = parseaddr(str(msg["Reply-To"] or ""))[1] or address
        if "@" not in reply_to:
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
        text = part.get_content() if part else ""
    except Exception:  # an unknown character set, a mail cut off half way, anything a stranger can write
        return ""
    if part.get_content_type() == "text/html":
        text = _TAG.sub(" ", text)
    kept = [x.strip() for x in text.splitlines() if not x.lstrip().startswith(">")]
    return _line(" ".join(kept), BODY_CHARS)


class Mail:
    def __init__(self, address: str, password: str, connect: Callable[..., imaplib.IMAP4] | None = None):
        self.address, self.password = address.strip(), password.replace(" ", "")  # Google shows it spaced
        self.connect = connect or imaplib.IMAP4_SSL

    @contextlib.contextmanager
    def session(self) -> Iterator[imaplib.IMAP4]:
        try:
            imap = self.connect(HOST, PORT, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)
        except OSError:
            raise MailError("I couldn't reach Gmail just now.") from None
        try:
            imap.login(self.address, self.password)
        except imaplib.IMAP4.error:
            with contextlib.suppress(Exception):
                imap.logout()
            raise MailError("Gmail wouldn't take my sign-in. The app password may be wrong.") from None
        try:
            yield imap
        except (imaplib.IMAP4.error, OSError):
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
            newest = [u.decode() for u in uids[-SCAN:]][::-1]
            people = []
            if newest:
                typ, rows = imap.uid("FETCH", ",".join(newest), HEADERS)
                got = []  # [uid, headers]; the server may put the uid after the headers
                for row in rows if typ == "OK" else []:
                    if isinstance(row, tuple):
                        m = _UID.search(row[0])
                        got.append([m[1].decode() if m else None, row[1]])
                    elif isinstance(row, bytes) and got and got[-1][0] is None and (m := _UID.search(row)):
                        got[-1][0] = m[1].decode()
                seen = {u: raw for u, raw in got if u}
                people = [x for u in newest if u in seen and (x := _letter(u, seen[u]))]
            shown = [x for x in people if x.key not in skip][:limit]
            for letter in shown if bodies else ():
                typ, rows = imap.uid("FETCH", letter.uid, f"(BODY.PEEK[]<0.{BODY_BYTES}>)")
                if typ == "OK" and rows and isinstance(rows[0], tuple):
                    letter.body = _text(rows[0][1])
            return len(people), len(uids) > SCAN, shown

    def save_drafts(self, drafts: list[tuple[Letter, str]]) -> list[str]:
        """Put each reply in the Drafts folder, unsent. Returns the keys of the mails now answered."""
        saved = []
        with self.session() as imap:
            folder = self.folder(imap)
            for letter, text in drafts:
                reply = EmailMessage()
                subject = (
                    letter.subject if letter.subject.lower().startswith("re:") else "Re: " + letter.subject
                )
                try:
                    reply["From"], reply["To"], reply["Subject"] = self.address, letter.address, subject
                    if letter.message_id:
                        reply["In-Reply-To"] = letter.message_id
                        reply["References"] = _line(f"{letter.references} {letter.message_id}", 800)
                except ValueError:  # an address or id the mail library will not write
                    continue
                reply.set_content(text)
                typ, _ = imap.append(folder, "\\Draft", time.time(), reply.as_bytes())
                if typ == "OK":
                    saved.append(letter.key)
        return saved

    @staticmethod
    def folder(imap: imaplib.IMAP4) -> str:
        """The Drafts folder as the server names it (it is translated for some accounts), quoted."""
        typ, rows = imap.list()
        for row in rows if typ == "OK" else []:
            m = _FOLDER.match(row) if isinstance(row, bytes) else None
            if m and b"\\Drafts" in m[1].split():
                name = m[2].decode("ascii", "replace").strip()
                return name if name.startswith('"') else f'"{name}"'
        return '"[Gmail]/Drafts"'
