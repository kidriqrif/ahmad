"""Laree coach outreach from the support mailbox (spec/SPEC-email-drafts.md).

Ahmad normally cannot send mail (ahmad/mail.py has no SMTP). This module is the one narrow exception the owner
asked for: reading replies and bounces for the Laree outreach emails sent on 1 January 2027, and sending
one fixed follow-up signed Ahmad between 6 and 12 January 2027, only where nobody replied or bounced and only
one email was sent before.

Limits (all enforced here and tested with fake servers):
- Only the addresses in the privately configured coach list (LAREE_OUTREACH_COACHES in ahmad.env) can ever be
  emailed. No real names or addresses live in this repository.
- Only the fixed follow-up text below, signed Ahmad, can ever be sent. No model output or user text enters it.
- Only between FOLLOWUP_FROM and FOLLOWUP_UNTIL (inclusive).
- IMAP reads use readonly=True and BODY.PEEK[], so nothing is marked as read.
- No email body, address, password or server error text is passed on in errors or written to the audit log.
"""

from __future__ import annotations

import contextlib
import email
import imaplib
import json
import re
import smtplib
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr

from ahmad.policy import Action

IMAP_HOST, IMAP_PORT = "imap.gmail.com", 993
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465
TIMEOUT = 30
SEND_GAP = 5  # seconds between SMTP sends

TARGET = "laree.coaches"
FROM_NAME = "Ahmad"
SUBJECT = "A training planner for coaches: could I show you?"
SINCE = "01-Jan-2027"
FOLLOWUP_FROM = date(2027, 1, 6)
FOLLOWUP_UNTIL = date(2027, 1, 12)
CHECK_FROM_HOUR = 9
STOP_AFTER = date(2027, 1, 20)
CHECK_RETRY = timedelta(hours=1)
MAX_SUBJECT = 100
MAX_SENDER = 60
MAX_COACHES = 10
_EMAIL = re.compile(r"^[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+\.[^@\s\x00-\x1f\x7f]+$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")

_ASK = r"(?:(?:can you|could you|please|check|did|have|has|any) )*"
_COACHES_WORD = r"(?:(?:the |laree |three )?(?:coach|coaches)(?:es)?|laree outreach)"
_CHECK = re.compile(
    rf"^{_ASK}(?:(?:are there |do i have |have i got )?(?:any )?(?:replies|answers|responses|bounces)"
    rf" (?:from|for|to|on) {_COACHES_WORD}"
    rf"|{_COACHES_WORD} (?:reply|replied|answer|answered|respond|responded|bounce|bounced|status|replies)"
    rf"|(?:check|read|show)(?: me)?(?: the)? {_COACHES_WORD}(?: replies| answers| emails| status)?"
    rf"|any laree (?:replies|responses|bounces))(?: yet| today| now)?(?: please)?$"
)
_FOLLOWUP = re.compile(
    r"^(?:(?:can you|could you|please) )*"
    r"(?:send|do) (?:the |my )?(?:laree |coach |coaches )?follow ?-?ups?"
    r"(?: (?:email|emails|mail|to (?:the )?(?:laree )?coaches))?(?: now)?(?: please)?$"
    r"|^(?:(?:can you|could you|please) )*follow ?-?up with (?:the )?(?:laree )?coaches(?: now)?(?: please)?$"
)


class OutreachError(Exception):
    """Said to the owner as it is, so it holds no server text, address or password."""


@dataclass
class Received:
    key: str
    sender: str
    subject: str
    bounce: bool


@dataclass
class CoachStatus:
    address: str
    label: str
    sent: int
    received: list[Received]

    @property
    def bounced(self) -> bool:
        return any(r.bounce for r in self.received)

    @property
    def replied(self) -> bool:
        return any(not r.bounce for r in self.received)

    @property
    def settled(self) -> bool:
        return bool(self.received)


def _line(text: object, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _header(msg: email.message.Message, name: str, limit: int) -> str:
    try:
        return _line(make_header(decode_header(msg[name] or "")), limit)
    except Exception:
        return ""


def _msg_key(msg: email.message.Message) -> str:
    mid = _line(msg["Message-ID"], 300)
    if mid:
        return mid
    return "|".join((_header(msg, "From", 200), _header(msg, "Date", 100), _header(msg, "Subject", 200)))


def _is_me(msg: email.message.Message, me: str) -> bool:
    _, addr = parseaddr(msg["From"] or "")
    me_low = me.strip().lower()
    if addr:
        return addr.strip().lower() == me_low
    return me_low in (msg["From"] or "").lower()


def _is_bounce(msg: email.message.Message) -> bool:
    return "mailer-daemon" in (msg["From"] or "").lower()


def _find_folder(imap: imaplib.IMAP4, flag: bytes, fallback: str) -> str:
    typ, rows = imap.list()
    for row in rows if typ == "OK" else []:
        if isinstance(row, bytes) and flag in row:
            m = re.search(rb'"([^"]+)"$', row)
            if m:
                return f'"{m[1].decode("ascii", "replace")}"'
    return f'"[Gmail]/{fallback}"'


def followup_body(greeting: str) -> str:
    return (
        f"Hi {greeting},\n\n"
        "Just following up once on Laree. If a call is too much, one answer would still help me: "
        "what takes the most time when you plan your athletes' week?\n\n"
        f"{FROM_NAME}\n"
        "Laree, https://laree-pi.vercel.app\n"
    )


def parse_coaches(raw: str) -> dict[str, tuple[str, str]]:
    """Parse LAREE_OUTREACH_COACHES JSON into {address: (greeting, sender_match)}. Never echoes input."""
    bad = "The Laree coach list isn't set up properly."
    try:
        items = json.loads(raw)
    except (ValueError, TypeError):
        raise OutreachError(bad) from None
    if not isinstance(items, list) or not (1 <= len(items) <= MAX_COACHES):
        raise OutreachError(bad)
    out: dict[str, tuple[str, str]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise OutreachError(bad)
        address = item.get("address")
        greeting = item.get("greeting")
        sender_match = item.get("match")
        if not (isinstance(address, str) and isinstance(greeting, str) and isinstance(sender_match, str)):
            raise OutreachError(bad)
        addr = address.strip().lower()
        greet = greeting.strip()
        smatch = sender_match.strip().lower()
        if (
            not _EMAIL.fullmatch(addr)
            or not (1 <= len(greet) <= 80)
            or _CTRL.search(greet)
            or not (1 <= len(smatch) <= 120)
            or _CTRL.search(smatch)
            or addr in out
        ):
            raise OutreachError(bad)
        out[addr] = (greet, smatch)
    return out


def build_followup(
    sender_address: str,
    to_address: str,
    first_message_id: str,
    coaches: dict[str, tuple[str, str]],
) -> EmailMessage:
    if to_address not in coaches:
        raise OutreachError("That address isn't on the Laree coach list.")
    greeting, _ = coaches[to_address]
    msg = EmailMessage()
    msg["From"] = formataddr((FROM_NAME, sender_address))
    msg["To"] = to_address
    msg["Subject"] = f"Re: {SUBJECT}"
    msg["Date"] = formatdate(localtime=True)
    domain = sender_address.split("@", 1)[1] if "@" in sender_address else "localhost"
    msg["Message-ID"] = make_msgid(domain=domain)
    if first_message_id:
        msg["In-Reply-To"] = msg["References"] = first_message_id
    msg.set_content(followup_body(greeting), cte="quoted-printable")
    return msg


def check_action() -> Action:
    return Action("read.email", target=TARGET, summary="check for replies from the Laree coaches")


def followup_action() -> Action:
    return Action(
        "reply.routine",
        target=TARGET,
        details={"approved_contact": True, "approved_template": True},
        summary="send the approved Laree follow-up to the coaches who haven't replied",
    )


def match(n: str) -> Action | None:
    if _FOLLOWUP.fullmatch(n):
        return followup_action()
    if _CHECK.fullmatch(n):
        return check_action()
    return None


def speak_status(statuses: list[CoachStatus]) -> str:
    parts = []
    for st in statuses:
        if st.replied:
            reply = next(r for r in st.received if not r.bounce)
            subject = reply.subject.rstrip("?!. ") or "no subject"
            parts.append(f"{st.label} replied, about {subject}.")
        elif st.bounced:
            parts.append(f"The email to {st.label} bounced.")
        elif st.sent >= 2:
            parts.append(f"Follow-up already sent to {st.label}, no reply yet.")
        else:
            parts.append(f"No reply from {st.label} yet.")
    if all(not st.received and st.sent <= 1 for st in statuses):
        return "No replies or bounces from the coaches yet."
    return " ".join(parts)


def speak_sent(
    sent: list[str], skipped: list[str], stopped: bool, coaches: dict[str, tuple[str, str]]
) -> str:
    if not sent:
        if stopped:
            return "Sending stopped before any Laree follow-up went out. Ask me again in a bit."
        return "No Laree follow-ups needed sending."
    labels = [coaches[a][0] for a in sent if a in coaches]
    who = ", ".join(labels)
    msg = f"Sent the Laree follow-up to {who}."
    if stopped:
        msg += " Sending stopped early, so ask me again later for the rest."
    elif skipped:
        msg += f" Skipped {len(skipped)}."
    return msg


def due_window(today: date) -> bool:
    return FOLLOWUP_FROM <= today <= FOLLOWUP_UNTIL


def active(today: date) -> bool:
    return today <= STOP_AFTER


def check_due(last_day: str, tried: str, t: datetime, all_settled: bool) -> bool:
    if all_settled or not active(t.date()) or t.hour < CHECK_FROM_HOUR:
        return False
    if last_day == t.date().isoformat():
        return False
    if tried:
        with contextlib.suppress(ValueError):
            if timedelta(0) <= t - datetime.fromisoformat(tried) < CHECK_RETRY:
                return False
    return True


def followup_due(done: bool, tried: str, t: datetime) -> bool:
    if done or not due_window(t.date()) or t.hour < CHECK_FROM_HOUR:
        return False
    if tried:
        with contextlib.suppress(ValueError):
            if timedelta(0) <= t - datetime.fromisoformat(tried) < CHECK_RETRY:
                return False
    return True


class Outreach:
    def __init__(
        self,
        address: str,
        password: str,
        coaches: dict[str, tuple[str, str]],
        *,
        imap_connect: Callable[..., imaplib.IMAP4] | None = None,
        smtp_connect: Callable[..., smtplib.SMTP_SSL] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not coaches:
            raise OutreachError("The Laree coach list isn't set up properly.")
        self.address = address.strip()
        self.password = password.replace(" ", "")
        self.coaches = dict(coaches)
        self.imap_connect = imap_connect or imaplib.IMAP4_SSL
        self.smtp_connect = smtp_connect or smtplib.SMTP_SSL
        self.sleep = sleep

    @contextlib.contextmanager
    def _imap(self):
        try:
            imap = self.imap_connect(
                IMAP_HOST, IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=TIMEOUT
            )
        except (OSError, imaplib.IMAP4.error):
            raise OutreachError("I couldn't reach the Laree mailbox just now.") from None
        try:
            imap.login(self.address, self.password)
        except (imaplib.IMAP4.error, UnicodeError, OSError):
            with contextlib.suppress(Exception):
                imap.logout()
            raise OutreachError("Gmail wouldn't take the Laree mailbox sign-in.") from None
        try:
            yield imap
        except (imaplib.IMAP4.error, OSError, UnicodeError):
            raise OutreachError("The Laree mailbox stopped answering me.") from None
        finally:
            with contextlib.suppress(Exception):
                imap.logout()

    def _threads(self, imap: imaplib.IMAP4) -> dict[str, tuple[list[email.message.Message], list[Received]]]:
        all_mail = _find_folder(imap, b"\\All", "All Mail")
        spam = _find_folder(imap, b"\\Junk", "Spam")
        ours_seen: dict[str, dict[str, email.message.Message]] = {a: {} for a in self.coaches}
        theirs_seen: dict[str, dict[str, Received]] = {a: {} for a in self.coaches}

        def read_msg(num: bytes) -> email.message.Message:
            typ, rows = imap.fetch(num, "(BODY.PEEK[])")
            if typ != "OK" or not rows or not isinstance(rows[0], tuple):
                raise OutreachError("The Laree mailbox gave me only part of a message.")
            return email.message_from_bytes(rows[0][1])

        def find(*query: str) -> list[bytes]:
            ok, rows = imap.search(None, "SINCE", SINCE, *query)
            if ok != "OK":
                raise OutreachError("The Laree mailbox search failed, so nothing was decided.")
            return (rows[0] or b"").split()

        for folder in dict.fromkeys((all_mail, spam)):
            if imap.select(folder, readonly=True)[0] != "OK":
                raise OutreachError("I couldn't open the Laree mailbox.")
            for addr, (_, sender_match) in self.coaches.items():
                nums = set(find("FROM", f'"{sender_match}"'))
                nums |= set(find("FROM", '"mailer-daemon"', "TEXT", f'"{addr}"'))
                for n in find("FROM", f'"{self.address}"', "TO", f'"{addr}"'):
                    msg = read_msg(n)
                    ours_seen[addr][_msg_key(msg)] = msg
                    typ, trow = imap.fetch(n, "(X-GM-THRID)")
                    if typ == "OK" and trow and isinstance(trow[0], bytes):
                        if m := re.search(rb"X-GM-THRID (\d+)", trow[0]):
                            nums |= set(find("X-GM-THRID", m[1].decode()))
                for n in sorted(nums):
                    msg = read_msg(n)
                    if _is_me(msg, self.address):
                        continue
                    key = _msg_key(msg)
                    sender_name, sender_addr = parseaddr(msg["From"] or "")
                    theirs_seen[addr][key] = Received(
                        key=key,
                        sender=_line(sender_name or sender_addr, MAX_SENDER),
                        subject=_header(msg, "Subject", MAX_SUBJECT),
                        bounce=_is_bounce(msg),
                    )
        return {a: (list(ours_seen[a].values()), list(theirs_seen[a].values())) for a in self.coaches}

    def check(self) -> list[CoachStatus]:
        """Read-only check for replies and bounces from the configured coaches."""
        with self._imap() as imap:
            found = self._threads(imap)
        return [
            CoachStatus(
                address=addr,
                label=self.coaches[addr][0],
                sent=len(ours),
                received=theirs,
            )
            for addr, (ours, theirs) in found.items()
        ]

    def send_followups(
        self,
        sent_before: set[str],
        *,
        today: date | None = None,
        halted: Callable[[], bool] | None = None,
        on_sent: Callable[[str], None] | None = None,
    ) -> tuple[list[str], list[str], bool]:
        """Send the one approved follow-up to each coach who has not replied or bounced and received only
        one prior email. Returns (sent_addresses, skipped_addresses, stopped_early)."""
        today = today or date.today()
        if not due_window(today):
            raise OutreachError("Follow-ups only go out between 6 and 12 January 2027.")
        with self._imap() as imap:
            found = self._threads(imap)
        todo: list[tuple[str, EmailMessage]] = []
        skipped: list[str] = []
        for addr, (ours, theirs) in found.items():
            if theirs or len(ours) != 1 or addr in sent_before:
                skipped.append(addr)
                continue
            first_id = _line(ours[0]["Message-ID"], 300)
            todo.append((addr, build_followup(self.address, addr, first_id, self.coaches)))
        if not todo:
            return [], skipped, False
        sent: list[str] = []
        stopped = False
        try:
            with self.smtp_connect(
                SMTP_HOST,
                SMTP_PORT,
                local_hostname="localhost",
                timeout=TIMEOUT,
                context=ssl.create_default_context(),
            ) as smtp:
                try:
                    smtp.login(self.address, self.password)
                except (smtplib.SMTPException, UnicodeError, OSError):
                    raise OutreachError(
                        "Gmail wouldn't take the Laree mailbox sign-in for sending."
                    ) from None
                for i, (addr, msg) in enumerate(todo):
                    if halted and halted():
                        stopped = True
                        break
                    smtp.send_message(msg)
                    sent.append(addr)
                    if on_sent:
                        on_sent(addr)
                    if i + 1 < len(todo):
                        self.sleep(SEND_GAP)
        except OutreachError:
            raise
        except (smtplib.SMTPException, OSError, UnicodeError):
            if not sent:
                raise OutreachError("I couldn't send the Laree follow-ups just now.") from None
            stopped = True
        return sent, skipped, stopped
