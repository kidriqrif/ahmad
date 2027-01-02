"""Laree coach outreach: reply checks and the one locked follow-up signed Ahmad. Never a real mailbox."""

import imaplib
import json
import re
import smtplib
from datetime import date, datetime
from email.message import EmailMessage

import pytest
from pydantic import SecretStr

from ahmad import outreach, skills
from ahmad.assistant import MAIL_UNVERIFIED, TOLD, Assistant
from ahmad.core.store import get_state, set_state
from ahmad.intents import normalise
from ahmad.policy import Action, Gate, level
from ahmad.server import Server

ME = "support.laree@example.com"
COACH_A = "coach-a@example.com"
CLUB_B = "club-b@example.org"
COACH_C = "coach-c@example.net"
COACHES = {
    COACH_A: ("Coach A", COACH_A),
    CLUB_B: ("Club B", "example.org"),
    COACH_C: ("Coach C", "example.net"),
}
COACHES_JSON = json.dumps(
    [{"address": addr, "greeting": g, "match": m} for addr, (g, m) in COACHES.items()],
    separators=(",", ":"),
)


def make_msg(frm, to, subject, mid, body="Hello", headers=None):
    m = EmailMessage()
    m["From"] = frm
    m["To"] = to
    m["Subject"] = subject
    m["Message-ID"] = mid
    m["Date"] = "Fri, 01 Jan 2027 10:00:00 +0800"
    for k, v in (headers or {}).items():
        m[k] = v
    m.set_content(body)
    return m.as_bytes()


class FakeOutreachImap:
    """Only read-only commands allowed."""

    def __init__(self, all_mail=None, spam=None, login_error=None):
        self.all_mail = all_mail if all_mail is not None else {}
        self.spam = spam if spam is not None else {}
        self.login_error = login_error
        self.said = []
        self.current = {}

    def __call__(self, host, port, ssl_context=None, timeout=None):
        self.said.append(("connect", host, port))
        assert ssl_context is not None
        return self

    def __getattr__(self, name):
        raise AssertionError(f"Outreach IMAP must never call {name}")

    def login(self, user, password):
        if self.login_error:
            raise self.login_error
        bytes(f'{user} "{password}"', "ascii")

    def logout(self):
        self.said.append(("logout",))

    def list(self):
        return "OK", [
            b'(\\HasNoChildren \\All) "/" "[Gmail]/All Mail"',
            b'(\\HasNoChildren \\Junk) "/" "[Gmail]/Spam"',
        ]

    def select(self, mailbox, readonly=False):
        assert readonly is True, "outreach must never open a mailbox writable"
        self.said.append(("select", mailbox, readonly))
        self.current = self.spam if "Spam" in mailbox else self.all_mail
        return "OK", [b"1"]

    def search(self, charset, *args):
        q = " ".join(args)
        hits = []
        for num, (raw, thrid) in self.current.items():
            text = raw.decode("utf8", "replace").lower()
            if "x-gm-thrid" in q.lower():
                want = q.split()[-1].strip('"')
                if thrid == want:
                    hits.append(num)
            elif 'from "mailer-daemon"' in q.lower():
                addr = q.split("TEXT", 1)[1].strip(' "').lower()
                if "mailer-daemon" in text and addr in text:
                    hits.append(num)
            elif "TO" in args:
                frm = args[args.index("FROM") + 1].strip('"').lower()
                to = args[args.index("TO") + 1].strip('"').lower()
                if f"from: {frm}" in text and f"to: {to}" in text:
                    hits.append(num)
            else:
                frm = args[args.index("FROM") + 1].strip('"').lower()
                from_line = next((ln for ln in text.splitlines() if ln.startswith("from:")), "")
                if frm in from_line:
                    hits.append(num)
        return "OK", [b" ".join(hits)]

    def fetch(self, num, spec):
        if "X-GM-THRID" in spec:
            return "OK", [b"1 (X-GM-THRID " + self.current[num][1].encode() + b")"]
        assert "BODY.PEEK[]" in spec
        return "OK", [(b"1 (BODY[] {1}", self.current[num][0]), b")"]


class FakeSmtp:
    def __init__(self, fail_after=None, login_error=None):
        self.sent = []
        self.fail_after = fail_after
        self.login_error = login_error
        self.connected = 0

    def __call__(self, host, port, local_hostname=None, timeout=None, context=None):
        self.connected += 1
        assert host == "smtp.gmail.com" and port == 465
        assert context is not None
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        if self.login_error:
            raise self.login_error
        bytes(f'{user} "{password}"', "ascii")

    def send_message(self, msg):
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise smtplib.SMTPException("dropped")
        self.sent.append(msg)


def standard_mail():
    return {
        b"1": (make_msg(ME, COACH_A, outreach.SUBJECT, "<s1@laree>"), "101"),
        b"2": (make_msg(ME, CLUB_B, outreach.SUBJECT, "<s2@laree>"), "102"),
        b"3": (make_msg(ME, COACH_C, outreach.SUBJECT, "<s3@laree>"), "103"),
    }


def make_box(imap, smtp=None):
    return outreach.Outreach(
        ME,
        "abcd efgh ijkl mnop",
        COACHES,
        imap_connect=imap,
        smtp_connect=smtp or FakeSmtp(),
        sleep=lambda _: None,
    )


def test_parse_coaches_validates_and_never_leaks_input(tmp_path):
    from ahmad.core import config, importenv

    assert outreach.parse_coaches(COACHES_JSON) == COACHES
    env_file = tmp_path / "ahmad.env"
    raw = f"LAREE_OUTREACH_COACHES={COACHES_JSON}\n".encode()
    parsed = importenv.parse(raw, "test")
    assert parsed["LAREE_OUTREACH_COACHES"] == COACHES_JSON
    env_file.write_bytes(raw)
    loaded = config.Settings(_env_file=env_file)
    assert loaded.laree_outreach_coaches is not None
    assert outreach.parse_coaches(loaded.laree_outreach_coaches.get_secret_value()) == COACHES
    for bad in (
        "",
        "not json",
        "[]",
        "{}",
        json.dumps([{"address": "not-an-email", "greeting": "Hi", "match": "x"}]),
        json.dumps([{"address": COACH_A, "greeting": "Bad\nLine", "match": COACH_A}]),
        json.dumps([{"address": COACH_A, "greeting": "A", "match": COACH_A}] * 2),
        json.dumps(
            [{"address": f"c{i}@example.com", "greeting": f"C{i}", "match": f"c{i}"} for i in range(11)]
        ),
    ):
        with pytest.raises(outreach.OutreachError) as exc:
            outreach.parse_coaches(bad)
        assert "example.com" not in str(exc.value) and "Bad" not in str(exc.value)


def test_check_is_read_only_and_dedupes_across_folders():
    sent = standard_mail()
    imap = FakeOutreachImap(all_mail=sent, spam={b"9": sent[b"1"]})
    statuses = make_box(imap).check()
    assert [s.sent for s in statuses] == [1, 1, 1]
    assert all(not s.received for s in statuses)
    assert outreach.speak_status(statuses) == "No replies or bounces from the coaches yet."


def test_check_catches_thread_reply_from_other_address_and_bounce():
    all_mail = standard_mail()
    all_mail[b"4"] = (
        make_msg("Other Person <other@example.com>", ME, f"Re: {outreach.SUBJECT}", "<r1@example>"),
        "101",  # same thread as Coach A
    )
    spam = {
        b"5": (
            make_msg(
                "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
                ME,
                "Delivery Status Notification (Failure)",
                "<b1@google>",
                body=f"Address not found: {CLUB_B}",
            ),
            "999",
        )
    }
    statuses = {s.address: s for s in make_box(FakeOutreachImap(all_mail, spam)).check()}
    assert statuses[COACH_A].replied and not statuses[COACH_A].bounced
    assert statuses[CLUB_B].bounced and not statuses[CLUB_B].replied
    assert not statuses[COACH_C].settled
    spoken = outreach.speak_status(list(statuses.values()))
    assert "Coach A replied" in spoken
    assert "Club B bounced" in spoken
    assert "No reply from Coach C yet" in spoken


def test_build_followup_locks_recipient_subject_and_ahmad_signature():
    with pytest.raises(outreach.OutreachError):
        outreach.build_followup(ME, "stranger@example.com", "<s1@laree>", COACHES)
    msg = outreach.build_followup(ME, COACH_A, "<s1@laree>", COACHES)
    assert msg["From"].startswith("Ahmad ")
    assert msg["To"] == COACH_A
    assert msg["Subject"] == f"Re: {outreach.SUBJECT}"
    assert msg["In-Reply-To"] == "<s1@laree>"
    body = msg.get_content()
    assert "Hi Coach A," in body and "\nAhmad\nLaree, https://laree-pi.vercel.app\n" in body


def test_followup_respects_date_window():
    imap = FakeOutreachImap(all_mail=standard_mail())
    smtp = FakeSmtp()
    box = make_box(imap, smtp)
    for day in (date(2027, 1, 5), date(2027, 1, 13)):
        with pytest.raises(outreach.OutreachError):
            box.send_followups(set(), today=day)
    assert smtp.connected == 0 and smtp.sent == []


def test_followup_skips_replied_bounced_already_sent_and_second_mail():
    all_mail = standard_mail()
    all_mail[b"4"] = (make_msg("Other <x@y.com>", ME, "Re: hi", "<r1@y>"), "101")  # Coach A replied
    all_mail[b"5"] = (make_msg(ME, CLUB_B, f"Re: {outreach.SUBJECT}", "<s2b@laree>"), "102")  # 2 sent
    smtp = FakeSmtp()
    sent, skipped, stopped = make_box(FakeOutreachImap(all_mail), smtp).send_followups(
        set(), today=date(2027, 1, 6)
    )
    assert sent == [COACH_C]
    assert set(skipped) == {COACH_A, CLUB_B}
    assert stopped is False
    assert [m["To"] for m in smtp.sent] == [COACH_C]

    # Passing COACH_C in sent_before skips it even before looking at SMTP.
    smtp2 = FakeSmtp()
    sent2, skipped2, _ = make_box(FakeOutreachImap(all_mail), smtp2).send_followups(
        {COACH_C}, today=date(2027, 1, 7)
    )
    assert sent2 == [] and set(skipped2) == {COACH_A, CLUB_B, COACH_C} and smtp2.connected == 0


def test_followup_stops_on_halt_and_records_partial_send():
    calls = 0

    def halted():
        nonlocal calls
        calls += 1
        return calls >= 2

    recorded = []
    smtp = FakeSmtp()
    sent, _, stopped = make_box(FakeOutreachImap(standard_mail()), smtp).send_followups(
        set(), today=date(2027, 1, 6), halted=halted, on_sent=recorded.append
    )
    assert stopped is True and len(sent) == 1 and recorded == sent


def test_errors_never_leak_secret_or_server_text():
    bad_imap = FakeOutreachImap(login_error=imaplib.IMAP4.error("secret-password@bad"))
    with pytest.raises(outreach.OutreachError) as exc:
        make_box(bad_imap).check()
    assert "secret" not in str(exc.value) and "password" not in str(exc.value)

    bad_smtp = FakeSmtp(login_error=smtplib.SMTPException("secret-smtp-error"))
    with pytest.raises(outreach.OutreachError) as exc2:
        make_box(FakeOutreachImap(standard_mail()), bad_smtp).send_followups(set(), today=date(2027, 1, 6))
    assert "secret" not in str(exc2.value)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("any replies from the coaches", ("read.email", outreach.TARGET)),
        ("did the coaches reply yet", ("read.email", outreach.TARGET)),
        ("check coach replies", ("read.email", outreach.TARGET)),
        ("any laree replies", ("read.email", outreach.TARGET)),
        ("send the laree follow-up", ("reply.routine", outreach.TARGET)),
        ("follow up with the coaches", ("reply.routine", outreach.TARGET)),
        ("any new email", ("read.email", "inbox")),
        ("draft my replies", ("draft", "drafts")),
    ],
)
def test_intent_matching(text, want):
    a = skills.match(normalise(text))
    assert a is not None and (a.kind, a.target) == want


def test_policy_keeps_reply_routine_guarded():
    a = outreach.followup_action()
    assert level(a, rules={}) == 2
    assert level(a, rules={}, paused=True) == 3
    assert level(a, rules={"reply.routine": 3}) == 3
    assert level(Action("reply.routine", target=outreach.TARGET), rules={}) == 3
    assert level(Action(a.kind, target=a.target, details=a.details, provenance="untrusted"), rules={}) == 3


async def test_unverified_speaker_cannot_check_or_send_outreach(settings, conn, monkeypatch):
    settings.laree_mail_address = ME
    settings.laree_mail_password = SecretStr("abcd efgh ijkl mnop")
    settings.laree_outreach_coaches = SecretStr(COACHES_JSON)
    a = Assistant(settings, conn)
    for phrase in ("any replies from the coaches", "send the laree follow-up"):
        out = [x async for x in a.hear(phrase, verified=False)]
        assert out == [MAIL_UNVERIFIED]
    assert "reply.routine" in TOLD


async def test_daily_nudge_checks_alerts_privately_and_sends_once(settings, conn, monkeypatch):
    settings.laree_mail_address = ME
    settings.laree_mail_password = SecretStr("abcd efgh ijkl mnop")
    settings.laree_outreach_coaches = SecretStr(COACHES_JSON)
    all_mail = standard_mail()
    all_mail[b"4"] = (
        make_msg(f"Coach A <{COACH_A}>", ME, f"Re: {outreach.SUBJECT}", "<r1@j>"),
        "101",
    )
    smtp = FakeSmtp()
    box = make_box(FakeOutreachImap(all_mail), smtp)
    srv = Server(settings, conn, owner_sid="S-1-5-21-1-2-3-1000")
    monkeypatch.setattr(srv.a.skills, "outreach_box", lambda: box)
    srv.clients.add(object())
    srv.a.skills._outreach_clock = lambda: date(2027, 1, 6)
    # Turn off brief/checkin/plan so this test isolates outreach.
    for key in ("brief.off", "checkin.off", "plan.off", "warnings.off"):
        set_state(conn, key, "1")

    t = datetime(2027, 1, 6, 9, 5).astimezone()
    assert await srv.nudge(t) == 2
    held = [r["text"] for r in conn.execute("SELECT text FROM reminders ORDER BY id").fetchall()]
    assert "new reply or bounce" in held[0] and COACH_A not in held[0] and "Coach A" not in held[0]
    assert "sent the Laree coach follow-up" in held[1] and COACH_C not in held[1]
    assert {m["To"] for m in smtp.sent} == {CLUB_B, COACH_C}
    assert set(json.loads(get_state(conn, "laree.outreach.sent"))) == {CLUB_B, COACH_C}

    # Same day again: nothing repeated, nothing resent.
    assert await srv.nudge(t.replace(minute=10)) == 0
    assert len(smtp.sent) == 2


async def test_daily_nudge_respects_pause_and_owner_rule(settings, conn, monkeypatch):
    settings.laree_mail_address = ME
    settings.laree_mail_password = SecretStr("abcd efgh ijkl mnop")
    settings.laree_outreach_coaches = SecretStr(COACHES_JSON)
    smtp = FakeSmtp()
    box = make_box(FakeOutreachImap(standard_mail()), smtp)
    srv = Server(settings, conn, owner_sid="S-1-5-21-1-2-3-1000")
    monkeypatch.setattr(srv.a.skills, "outreach_box", lambda: box)
    srv.clients.add(object())
    srv.a.skills._outreach_clock = lambda: date(2027, 1, 6)
    for key in ("brief.off", "checkin.off", "plan.off", "warnings.off"):
        set_state(conn, key, "1")

    set_state(conn, "autonomy_paused", "1")
    t = datetime(2027, 1, 6, 9, 5).astimezone()
    await srv.nudge(t)
    assert smtp.sent == []

    set_state(conn, "autonomy_paused", "0")
    (settings.ahmad_home / "autonomy.yaml").write_text(
        "rules:\n  - said: always ask about replies\n    kind: reply.routine\n    level: 3\n",
        encoding="utf-8",
    )
    await srv.nudge(t.replace(minute=10))
    assert smtp.sent == []
    assert len(srv.a.gate.waiting()) == 1
    # Next hour: does not queue a second duplicate approval.
    await srv.nudge(t.replace(hour=11))
    assert len(srv.a.gate.waiting()) == 1


async def test_verified_owner_hears_status_and_followup_end_to_end(settings, conn, monkeypatch):
    settings.laree_mail_address = ME
    settings.laree_mail_password = SecretStr("abcd efgh ijkl mnop")
    settings.laree_outreach_coaches = SecretStr(COACHES_JSON)
    smtp = FakeSmtp()
    box = make_box(FakeOutreachImap(standard_mail()), smtp)
    a = Assistant(settings, conn)
    monkeypatch.setattr(a.skills, "outreach_box", lambda: box)
    a.skills._outreach_clock = lambda: date(2027, 1, 6)

    reply = [x async for x in a.hear("any replies from the coaches", verified=True)]
    assert reply == ["No replies or bounces from the coaches yet."]
    sent = [x async for x in a.hear("send the laree follow-up", verified=True)]
    assert "Coach A" in sent[0] and "Club B" in sent[0] and "Coach C" in sent[0]
    assert len(smtp.sent) == 3
    # Chat history keeps only the fixed placeholder, never coach names.
    hist = " ".join(m["content"] for m in a.history if m["role"] == "assistant")
    assert "Coach A" not in hist and "Coach C" not in hist


async def test_handler_refuses_wrong_target_or_missing_flags(settings, conn):
    settings.laree_mail_address = ME
    settings.laree_mail_password = SecretStr("abcd efgh ijkl mnop")
    settings.laree_outreach_coaches = SecretStr(COACHES_JSON)
    s = skills.Skills(settings, conn, lambda *_: None)
    gate = Gate(conn, settings.ahmad_home / "autonomy.yaml")
    s.register(gate)
    out = await gate.run(
        Action("reply.routine", target="other", details={"approved_contact": True, "approved_template": True})
    )
    assert out.status == "failed"
    assert not re.search(r"gmail|smtp|@", out.text, re.I)


def test_due_check_stops_when_settled_or_after_cutoff():
    t_ok = datetime(2027, 1, 5, 10, 0).astimezone()
    assert outreach.check_due("", "", t_ok, False) is True
    assert outreach.check_due("", "", t_ok, True) is False
    assert outreach.check_due("", "", datetime(2027, 1, 21, 10, 0).astimezone(), False) is False
    assert outreach.check_due("", "", datetime(2027, 1, 5, 8, 59).astimezone(), False) is False
