"""The owner's 20 agents: who is asked, what each may see, and what is done with what they write."""

import asyncio
import json
import os
import sys
import time
from datetime import date, datetime, timedelta

import pytest
from conftest import FakeBrain, until
from openpyxl import Workbook
from test_mail import LIST, PEOPLE, FakeImap

from ahmad import agents, mail, skills
from ahmad.assistant import AGENT_SILENT, AGENT_UNVERIFIED, LAREE_UNVERIFIED, YES_UNVERIFIED, Assistant
from ahmad.brains import ClaudeAgent
from ahmad.core.store import set_state
from ahmad.intents import normalise
from ahmad.voice.daemon import Voice

PIECE = f"Two clauses are bad.\n{agents.DRAFT_MARK}\n# Lease\nRent is 900."


class Script(FakeBrain):
    """Answers with each of `replies` in turn."""

    def __init__(self, *replies):
        super().__init__()
        self.replies = list(replies)
        self.systems, self.files = [], []

    async def ask(self, system, messages, heard=None, files=None):
        self.systems.append(system)
        self.files.append(files)
        self.reply = self.replies.pop(0)
        return await super().ask(system, messages)


@pytest.fixture
def a(settings, conn, brains):
    return Assistant(settings, conn, brains)


def hire(a, *replies, web=""):
    brain = Script(*replies)
    a.brains[f"agent {web}".strip()] = brain
    return brain


async def ask(a, text, verified=True, **how):
    trace = {}
    return "\n".join([x async for x in a.hear(text, verified, trace, **how)]), trace


def put(a, name, file, text):
    folder = a.desk.folder(agents.BY_NAME[name])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / file).write_text(text, encoding="utf-8")


def test_there_are_twenty_and_each_answers_to_its_name():
    assert len(agents.BY_NAME) == 20
    for a in agents.AGENTS:
        for said in (
            f"Ask my {a.title} to help me",
            a.title,
            f"{a.title}, look at this",
            f"run the {a.title}",
        ):
            assert agents.match(normalise(said), said) is a, said
            assert skills.match(normalise(said), raw=said) is None, said


@pytest.mark.parametrize(
    ("said", "name"),
    [
        ("red team my plan to sell at the fair", "red-team"),
        ("log a decision", "decision-journal"),
        ("who owes me what?", "promise-keeper"),
        ("prep me for my meetings", "meeting-strategist"),
        ("read this contract", "contract-reader"),
        ("make me a cash flow forecast", "finance-chief"),
        ("today's lesson please", "private-tutor"),
        ("fact check that", "quality-controller"),
    ],
)
def test_other_words_for_them(said, name):
    assert agents.match(normalise(said), said).name == name


@pytest.mark.parametrize(
    "said",
    [
        "should I hire a data analyst?",
        "what does a chief of staff do",
        "how much does a private tutor cost",
        "search for research analyst jobs",
        "who is on the red team",
        "I made a decision",
    ],
)
def test_talking_about_one_is_no_request(said):
    assert agents.match(normalise(said), said) is None


async def test_only_the_owner_gets_them(a):
    brain = hire(a)
    assert (await ask(a, "ask my red team about this", verified=False))[0] == AGENT_UNVERIFIED
    text, trace = await ask(a, "ask my red team about this", verified=False, texted=True)  # a limited phone
    assert text == AGENT_UNVERIFIED and trace["private"] is False
    assert brain.calls == 0 and not a.desk.root.exists()
    assert Voice.loosens("ask my chief of staff what needs me")  # counts only as the laptop heard it


async def test_laree_stays_with_its_own_team(a, brains):
    brain = hire(a)
    brains["claude_team"] = brains["claude"]
    await ask(a, "ask my content studio for a post about laree")
    assert brain.calls == 0


async def test_a_piece_is_checked_and_saved_and_never_replaced(a):
    put(a, "contract-reader", "lease.txt", "Rent is 800.")
    brain = hire(a, PIECE, "FIX: rent is 800, in the lease\nHOLD: the end date", PIECE, "PASS")
    said, trace = await ask(a, "ask my contract reader to look")
    assert said == (
        "Two clauses are bad. My check found 1 to fix and 1 without a source, listed at the end. "
        "It's saved in the contract-reader folder."
    )
    assert trace["private"] and trace["owner_only"]
    assert "Rent is 800." in brain.seen[0][-1]["content"]
    assert "Rent is 800." in brain.seen[1][-1]["content"] and "Rent is 900." in brain.seen[1][-1]["content"]
    await ask(a, "ask my contract reader to look")
    written = sorted((a.desk.folder(agents.BY_NAME["contract-reader"]) / "written").iterdir())
    assert len(written) == 2
    texts = [p.read_text("utf-8") for p in written]
    assert any("- To fix: rent is 800" in t and "- No source: the end date" in t for t in texts)
    assert any("Nothing found to fix." in t for t in texts)


async def test_a_check_that_fails_is_said(a):
    put(a, "contract-reader", "lease.txt", "Rent is 800.")
    hire(a, PIECE, "Looks great to me!")
    assert "I couldn't check it" in (await ask(a, "read my contract"))[0]


async def test_a_text_and_a_call_get_the_piece(a, trusted_phone, monkeypatch):
    monkeypatch.setattr("ahmad.core.notify.configured", lambda s: True)
    put(a, "contract-reader", "lease.txt", "Rent is 800.")
    hire(a, PIECE, "PASS", PIECE, "PASS")
    said, trace = await ask(a, "read my contract", verified=False, texted=True)
    assert "# Lease" not in said and trace["piece"].startswith("# Lease")
    said, trace = await ask(a, "read my contract", verified=False, call=True)
    assert "# Lease" not in said and trace["piece"].startswith("# Lease")


async def test_what_is_missing_is_said_without_a_model(a):
    brain = hire(a)
    assert "I need the contract." in (await ask(a, "ask my contract reader to look"))[0]
    put(a, "contract-reader", "lease.doc", "x")
    assert "I can't read lease.doc" in (await ask(a, "read my contract"))[0]
    put(a, "contract-reader", "lease.pdf", "%PDF")
    assert "I couldn't read lease.pdf: it seems damaged" in (await ask(a, "read my contract"))[0]
    assert (await ask(a, "ask my promise keeper what is late"))[0] == skills.NO_MAIL
    assert brain.calls == 0
    (a.desk.folder(agents.BY_NAME["contract-reader"]) / "lease.pdf").unlink()
    put(a, "contract-reader", "lease.txt", "x" * (agents.MAX_FILES + 1))
    assert "too much" in (await ask(a, "read my contract"))[0]  # never half of it


async def test_no_other_model_stands_in(a, brains):
    a.brains["agent"] = FakeBrain(fail=True)
    assert (await ask(a, "ask my red team about my plan"))[0] == AGENT_SILENT
    assert brains["nim"].calls == brains["claude"].calls == brains["haiku"].calls == 0


async def test_an_answer_goes_back_to_the_agent_that_asked(a, brains):
    brain = hire(a, "What did you turn down?", "And how sure are you?")
    await ask(a, "log a decision: I take the job")
    await ask(a, "staying where I am")
    assert "I take the job" in str(brain.seen[1]) and "What did you turn down?" in str(brain.seen[1])
    a.history[-1]["agent_at"] = time.monotonic() - agents.FOLLOW_UP - 1
    await ask(a, "how are you")
    assert brain.calls == 2 and brains["nim"].calls == 1


async def test_a_voice_that_may_not_be_the_owners_gets_no_follow_up(a):
    brain = hire(a, "What did you turn down?")
    await ask(a, "log a decision: I take the job")
    await ask(a, "tell me what he said", verified=False)
    assert brain.calls == 1


async def test_a_decision_is_kept_and_asked_about_later(a, conn):
    piece = f"Logged.\n{agents.DRAFT_MARK}\n# Decision: take the job\n70 percent sure."
    brain = hire(a, piece, "None is due yet.")
    said, _ = await ask(a, "log a decision: I take the job")
    assert "I'll ask you how it went on" in said and brain.calls == 1  # the owner's own words are not checked
    row = conn.execute("SELECT due, text FROM reminders").fetchone()
    assert "take the job" in row["text"]
    assert (datetime.fromisoformat(row["due"]).astimezone().date() - date.today()).days == agents.REVIEW
    await ask(a, "review my decisions")
    assert "70 percent sure." in brain.seen[1][-1]["content"]


async def test_one_that_opens_pages_sees_nothing_private(a):
    a.desk.prepare()
    (a.desk.root / "profile.md").write_text("SECRET-PROFILE", encoding="utf-8")
    a._remember(a.epoch, "SECRET-TALK", "fine", True)
    web = hire(a, "Yes.", web=agents.WEB)
    await ask(a, "ask my research analyst whether tea is healthy")
    assert "SECRET" not in str(web.seen) + str(web.systems)
    plain = hire(a, "No plan.")
    await ask(a, "ask my red team about my plan")
    assert "SECRET-PROFILE" in str(plain.seen) and "SECRET-TALK" in str(plain.seen)
    for x in agents.AGENTS:  # mail and the calendar never go to one that can open a page
        assert not (x.web == agents.WEB and x.sees)


async def test_notes_for_next_time_are_replaced(a):
    put(a, "competitor-watcher", "list.txt", "Acme https://acme.example")
    first = f"This is the starting point.\n{agents.KEEP_MARK}\nAcme: 10 dollars"
    brain = hire(a, first, f"Up.\n{agents.KEEP_MARK}\nAcme: 12 dollars", web=agents.WEB)
    assert (await ask(a, "ask my competitor watcher what changed"))[0] == "This is the starting point."
    await ask(a, "ask my competitor watcher what changed")
    assert "Acme: 10 dollars" in brain.seen[1][-1]["content"]
    assert a.desk.kept(agents.BY_NAME["competitor-watcher"])[0].strip() == "Acme: 12 dollars"


async def test_the_chief_of_staff_goes_on_without_mail(a):
    brain = hire(a, "A quiet day.")
    await ask(a, "remind me tomorrow at 5 pm to pay rent")
    assert (await ask(a, "ask my chief of staff what needs me"))[0] == "A quiet day."
    seen = brain.seen[0][-1]["content"]
    assert "pay rent" in seen and f"Not available: {skills.NO_MAIL}" in seen and "The calendar" in seen


async def test_the_forecast_is_added_up_by_code(a):
    put(a, "finance-chief", "bank.csv", "balance,100")
    today = date.today()
    got = {
        "balance": 100,
        "currency": "SGD",
        "items": [{"date": today.isoformat(), "amount": -40.1, "who": "Rent", "what": "rent"}],
        "assumed": [],
    }
    brain = hire(a, json.dumps(got), "Fine.")
    await ask(a, "ask my finance chief for a forecast")
    assert "| 0.00 | 40.10 | 59.90 |" in brain.seen[1][-1]["content"]


def test_the_largest_customer_pays_late():
    items = [
        {"date": "2027-01-05", "amount": 500, "who": "Big", "what": "invoice"},
        {"date": "2027-01-05", "amount": 50, "who": "Small", "what": "invoice"},
        {"date": "2027-01-12", "amount": -300, "who": "Rent", "what": "rent"},
        {"date": "2028-01-12", "amount": -999, "who": "Far", "what": "later"},
    ]
    got = "```json\n" + json.dumps({"balance": 100, "currency": "SGD", "items": items}) + "\n```"
    text = agents.forecast(got, date(2027, 1, 1))
    expected, late = text.split("### If the largest customer (Big) pays 30 days late")
    assert "Lowest: 100.00 (today)." in expected
    assert "| 01 Jan | 550.00 | 0.00 | 650.00 |" in expected
    assert "Lowest: -150.00 (the week of 08 January)." in late
    assert late.count("| 350.00 |") == 9  # both end the same, once Big has paid
    assert "1 outside the 13 weeks" in late and "Far" not in late


@pytest.mark.parametrize(
    "answer", ["sorry", '{"balance": null, "items": []}', '{"balance": 1, "items": [{}]}']
)
def test_no_forecast_is_made_up(answer):
    with pytest.raises(agents.Unusable):
        agents.forecast(answer, date(2027, 1, 1))


def test_a_csv_is_added_up_by_week():
    text = 'Date,Sales,Shop\n04/01/2027,"1,200",A\n06/01/2027,300,A\n'
    text += "11/01/2027,x,A\n11/01/2027,,B\n04/01/2027,1\n"
    got = agents.by_week("s.csv", text)
    assert "5 rows, 0 repeated, 1 with the wrong number of columns" in got
    assert "Sales: total 1,500.00, lowest 300.00, highest 1,200.00, 1 empty, 1 not a number." in got
    assert "- week of 2027-01-04: 1,500.00" in got and "Shop" not in got
    assert "nothing is added up by week" in agents.by_week("s.csv", "Sales\n5\n")


def test_recent_mail_is_only_looked_at():
    imap = FakeImap(folders=[b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Gesendet"'])
    got = mail.Mail("me@example.com", "pw", connect=imap).recent(3, 5)
    # a list and a robot are left out of what came in, not of what the owner sent
    got, more = got
    assert (
        more is False
        and len(got) == 4
        and got[0].startswith("From: Sam Lee")
        and "Are you free at noon?" in got[0]
    )
    assert all(x.startswith("Sent by the owner to") for x in got[1:])
    assert [s for s in imap.said if s[0] == "select"] == [
        ("select", "INBOX", True),
        ("select", '"[Gmail]/Gesendet"', True),
    ]
    assert {s[0] for s in imap.said} == {"connect", "login", "select", "uid", "logout"}


def test_a_mail_behind_newsletters_is_found_and_a_failed_look_is_said():
    many = {b"1": PEOPLE} | {str(i).encode(): LIST for i in range(2, 90)}
    got, more = mail.Mail("me@example.com", "pw", connect=FakeImap(mail_in=many)).recent(3, 5)
    assert got[0].startswith("From: Sam Lee") and more  # more were sent than are shown
    with pytest.raises(mail.MailError):
        mail.Mail("me@example.com", "pw", connect=FakeImap(body_fails=["11"])).recent(3, 5)


@pytest.fixture
def inbox(a, monkeypatch):
    class Box:
        looks = 0

        def recent(self, days, limit):
            self.looks += 1
            return ["From: Sam\n\nSECRET-MAIL"], False

    box = Box()
    monkeypatch.setattr(a.skills, "mailbox", lambda: box)
    return box


async def test_a_rule_to_ask_about_email_holds_for_agents(a, inbox):
    brain = hire(a, "Sam waits for you.")
    await ask(a, "always ask me about my email")
    said, _ = await ask(a, "ask my promise keeper what is late")
    assert "I need your okay to give your recent mail" in said and inbox.looks == brain.calls == 0
    assert (await ask(a, "yes"))[0] == skills.AGENT_READY  # not the mails themselves
    put(a, "deal-coach", "deals.txt", "Acme, 500")
    said, _ = await ask(a, "ask my deal coach what is at risk")  # the yes was not for this one
    assert "I need your okay" in said and inbox.looks == 1 and brain.calls == 0
    assert (await ask(a, "ask my promise keeper what is late"))[0] == "Sam waits for you."
    assert inbox.looks == 1 and "SECRET-MAIL" in brain.seen[0][-1]["content"]


async def test_what_an_agent_said_goes_to_no_other_model(a, brains, inbox):
    brain = hire(a, "SECRET-MAIL says noon. Is that fine?", "Good.")
    await ask(a, "ask my promise keeper what is late")
    assert not a.skills.for_agents  # used up
    await ask(a, "noon is good")
    assert "SECRET-MAIL says noon" in str(brain.seen[1])  # the agent itself still knows
    a.history[-1]["agent_at"] = float("-inf")  # not 0: a clock can have started just now
    await ask(a, "how are you")
    assert brains["nim"].calls == 1 and "SECRET-MAIL" not in str(brains["nim"].seen)


async def test_nor_with_a_laree_question_just_after_the_laptop_started(a, brains, inbox, monkeypatch):
    hire(a, "SECRET-MAIL says noon.")
    brains["claude_team"] = brains["claude"]

    async def material(*_):
        return "docs"

    monkeypatch.setattr(a.skills.laree, "material", material)
    monkeypatch.setattr("ahmad.assistant.time.monotonic", lambda: 60.0)
    await ask(a, "ask my promise keeper what is late")
    await ask(a, "how's laree doing")
    assert brains["claude"].calls == 1 and "SECRET-MAIL" not in str(brains["claude"].seen)


async def test_two_jobs_of_one_agent_do_not_overlap(a):
    put(a, "competitor-watcher", "list.txt", "Acme https://acme.example")
    brain = hire(a, f"One.\n{agents.KEEP_MARK}\nfirst", f"Two.\n{agents.KEEP_MARK}\nsecond", web=agents.WEB)
    answer, plain = asyncio.Event(), brain.ask

    async def slow(*args, **kw):
        got = await plain(*args, **kw)
        await answer.wait()
        return got

    brain.ask = slow
    jobs = [asyncio.create_task(ask(a, "ask my competitor watcher what changed")) for _ in range(2)]
    await until(lambda: brain.calls)
    await asyncio.sleep(0.05)
    assert brain.calls == 1  # the second waits for the first one's notes
    answer.set()
    await asyncio.gather(*jobs)
    assert "first" in brain.seen[1][-1]["content"]


async def test_the_check_sees_the_talk_before(a):
    a._remember(a.epoch, "my budget is 700", "okay", False)
    brain = hire(a, f"Weak.\n{agents.DRAFT_MARK}\n# Plan\n700 is thin.", "PASS")
    await ask(a, "red team my plan")
    assert "my budget is 700" in str(brain.seen[1])


async def test_open_to_dos_are_not_lost_behind_done_ones(a):
    folder = a.s.ahmad_work / "notes"
    folder.mkdir()
    (folder / "todo.md").write_text("- [ ] pay rent\n" + "- [x] done\n" * 120, encoding="utf-8")
    assert a.skills.lists()["Open to-dos"] == "- [ ] pay rent"


async def test_numbers_said_aloud_are_added_up_too(a):
    got = {"balance": 9, "items": [{"date": date.today().isoformat(), "amount": -4, "who": "x", "what": "y"}]}
    brain = hire(a, json.dumps(got), "Fine.")
    await ask(a, "ask my finance chief for a forecast " + "with nine dollars in the bank " * 7)
    assert "nine dollars" in brain.seen[0][-1]["content"] and "| 5.00 |" in brain.seen[1][-1]["content"]


def test_a_csv_that_cannot_be_read_is_said():
    with pytest.raises(agents.Unusable, match="s.csv"):
        agents.by_week("s.csv", 'Sales\n"' + "x" * 140_000)


def test_odd_cells_do_not_spoil_the_sums():
    got = agents.by_week("s.csv", "Empty,Date,Sales\n ,2027-01-04,100\n ,2027-01-05,NaN\n")
    assert "total 100.00" in got and "1 not a number" in got and "- week of 2027-01-04: 100.00" in got


def test_only_the_web_ones_get_tools(settings, monkeypatch):
    monkeypatch.setattr(ClaudeAgent, "launcher", lambda self: ["claude"])
    plain, web = ClaudeAgent(settings).command("x"), ClaudeAgent(settings, agents.WEB).command("x")
    assert plain[plain.index("--tools") + 1] == "" and "--allowedTools" not in plain
    assert web[web.index("--tools") + 1] == web[web.index("--allowedTools") + 1] == "WebSearch,WebFetch"


# --- files ------------------------------------------------------------------------------------------------

PNG = b"\x89PNG and the rest"


async def test_a_picture_goes_to_every_look_at_the_job(a):
    a.desk.take(agents.BY_NAME["finance-chief"], [("bank.png", PNG)])
    got = json.dumps(
        {
            "balance": 10,
            "currency": "SGD",
            "items": [{"date": f"{datetime.now():%Y-%m-%d}", "amount": 5, "who": "Sam", "what": "bill"}],
        }
    )
    brain = hire(a, got, PIECE, "PASS")  # the amounts, the piece, the check
    await ask(a, "ask my finance chief for the forecast")
    assert [f[-1]["source"]["media_type"] for f in brain.files] == ["image/png"] * 3
    assert "bank.png\n(a picture, attached)" in brain.seen[1][-1]["content"]
    assert all("not its address" in msgs[-1]["content"] for msgs in brain.seen)


async def test_an_excel_file_is_added_up_like_csv(a):
    book = Workbook()
    book.active.title = "May"
    for row in (["Day", "Total"], ["2027-01-04", 12], ["2027-01-05", 30]):
        book.active.append(row)
    folder = a.desk.folder(agents.BY_NAME["data-analyst"])
    folder.mkdir(parents=True)
    book.save(folder / "sales.xlsx")
    brain = hire(a, "Up.")
    await ask(a, "ask my data analyst what changed")
    assert "sales, sheet May.csv: 2 rows" in brain.seen[0][-1]["content"]
    assert "Total: total 42.00" in brain.seen[0][-1]["content"] and brain.files == [None]


async def test_only_the_last_files_sent_count_and_only_for_a_day(a):
    agent = agents.BY_NAME["contract-reader"]
    put(a, agent.name, "mine.txt", "MINE")
    first = a.desk.take(agent, [("one.txt", b"ONE")])
    second = a.desk.take(agent, [("two.txt", b"TWO")])
    assert first != second
    assert set((await a.desk.files(agent))[0]) == {"mine.txt", "two.txt"}
    assert set((await a.desk.files(agent, first))[0]) == {"mine.txt", "one.txt"}  # what came with a request
    same = a.desk.take(agent, [("mine.txt", b"NEW")])
    assert sorted((await a.desk.files(agent))[0].values()) == ["MINE", "NEW"]
    for i, folder in enumerate((first, second, same)):
        os.rename(folder, folder.with_name((datetime.now() - timedelta(hours=25 + i)).strftime(agents._SENT)))
    assert set((await a.desk.files(agent))[0]) == {"mine.txt"}


def test_only_what_was_sent_is_deleted_and_only_after_30_days(a):
    agent = agents.BY_NAME["contract-reader"]
    put(a, agent.name, "mine.txt", "MINE")
    a.desk.save(agent, "# Piece")
    new, old = (a.desk.take(agent, [("a.txt", b"x")]) for _ in range(2))
    old = old.rename(old.with_name((datetime.now() - timedelta(days=31)).strftime(agents._SENT)))
    other = old.with_name("2020-01-01 my own")
    other.mkdir()
    a.desk.tidy()
    assert not old.exists() and new.exists() and other.exists()
    assert (a.desk.folder(agent) / "mine.txt").exists() and list((a.desk.folder(agent) / "written").iterdir())


def test_a_name_that_was_sent_is_only_a_name(a):
    names = [
        "../../evil.txt",
        "C:\\x\\a.PDF",
        "con.txt",
        "a:b\n## c.txt",
        "same.txt",
        "same.txt",
        ".txt.txt",
        "x" * 300 + ".txt",
    ]
    folder = a.desk.take(agents.BY_NAME["red-team"], [(n, b"x") for n in names])
    kept = sorted(p.name for p in folder.iterdir())
    assert len(kept) == len(names) and {"_con.txt", "same.txt", "same 2.txt", "a b ## c.txt"} >= {
        n for n in kept if n.startswith(("_con", "same"))
    }
    assert not any(c in n for n in kept for c in ":\n#/\\") and max(map(len, kept)) < 90


async def test_a_picture_of_another_kind_or_too_big_is_said(a):
    agent = agents.BY_NAME["contract-reader"]
    for data, why in ((b"ftypheic", "isn't a photo"), (PNG + bytes(agents.MAX_PICTURE), "too big")):
        with pytest.raises(agents.Unusable, match=why):
            await a.desk.files(agent, a.desk.take(agent, [("a.jpg", data)]))


async def test_a_file_that_takes_too_long_is_given_up(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "READ_WAIT", 0)
    assert "too long" in (await agents._read_apart(tmp_path / "a.pdf"))["error"]


@pytest.mark.parametrize(
    "said",
    [
        "for my contract reader",
        "This is for the contract reader: what am I signing?",
        "contract reader",
        "give it to my contract reader",
        "what am I signing",
    ],
)
def test_who_a_file_is_for(said):
    assert agents.meant(said).name == "contract-reader"
    assert agents.meant("is a contract reader worth it") is None and agents.meant("") is None


async def test_claude_is_given_the_pictures(settings, tmp_path, monkeypatch):
    code = (
        "import sys,json; m=json.loads(sys.stdin.buffer.readline()); "
        "print('{}'); "
        "print(json.dumps({'type':'result','subtype':'success','result':json.dumps([m,sys.argv])}))"
    )
    monkeypatch.setattr(ClaudeAgent, "launcher", lambda self: [sys.executable, "-c", code])
    block = {"type": "image", "source": {}}
    m, argv = json.loads(
        await ClaudeAgent(settings).ask("s", [{"role": "user", "content": "hi"}], files=[block])
    )
    assert m["message"]["content"] == [block, {"type": "text", "text": "Owner: hi"}]
    assert argv[argv.index("--input-format") + 1] == argv[argv.index("--output-format") + 1] == "stream-json"


# --- what all of them should know -------------------------------------------------------------------------


LINE = "- my best customer is Acme\n"


async def test_the_owner_tells_the_agents_something_and_takes_it_back(a):
    profile = a.desk.root / "profile.md"
    said = "Remember for my agents that my best customer is Acme."
    assert (await ask(a, said, verified=False))[0].startswith("I only change that") and not profile.exists()
    assert Voice.loosens(said)
    text, trace = await ask(a, said)
    assert text == "Okay, my agents will know: my best customer is Acme."
    assert trace["owner_only"] and profile.read_text("utf-8") == agents.PROFILE + LINE
    assert (await ask(a, "undo that"))[0] == "Okay, taken back."
    assert profile.read_text("utf-8") == agents.PROFILE
    await ask(a, "tell my agents that I live in Singapore")
    assert "- I live in Singapore\n" in profile.read_text("utf-8")
    profile.write_text("x" * agents.MAX_PROFILE, "utf-8")
    assert "is full" in (await ask(a, "tell my agents that I moved"))[0]


def test_a_job_for_the_agents_is_nothing_to_remember():
    for said in ("tell my agents to stop", "tell my agents about it", "what do my agents do"):
        assert agents.for_profile(normalise(said)) is None


async def test_files_that_could_not_all_be_saved_are_not_used(a, monkeypatch):
    agent = agents.BY_NAME["contract-reader"]
    a.desk.take(agent, [("old.txt", b"OLD")])
    monkeypatch.setattr(agents.shutil, "rmtree", lambda *_, **__: None)  # nor when it cannot be cleared away
    real = agents.Path.write_bytes

    def full(path, data):
        if path.name == "b.txt":
            raise OSError
        return real(path, data)

    monkeypatch.setattr(agents.Path, "write_bytes", full)
    with pytest.raises(OSError):
        a.desk.take(agent, [("a.txt", b"A"), ("b.txt", b"B")])
    assert (await a.desk.files(agent))[0] == {"old.txt": "OLD"}
    assert len(a.desk._sent(agent, agents.PART)) == 1  # which tidy() deletes later


def test_a_reserved_name_with_dots_can_be_saved(a):
    folder = a.desk.take(agents.BY_NAME["red-team"], [("con.backup.txt", b"x")])
    assert [p.name for p in folder.iterdir()] == ["_con.backup.txt"]


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        ("Remember for my agents that my name is \u674e.", "my name is \u674e"),
        ("Tell my agents that \u674e is my best customer", "\u674e is my best customer"),
        ("Remember for my agents that that client pays late", "that client pays late"),
        ("Tell my agents that\u674e is my best customer", "\u674e is my best customer"),
        ("Tell my agents that \u674e\u5148\u751f", "\u674e\u5148\u751f"),
        ("For my agents, remember: I charge $90/hour!", "I charge $90/hour"),
    ],
)
async def test_what_the_agents_should_know_is_kept_whole(a, said, kept):
    await ask(a, said)
    assert (a.desk.root / "profile.md").read_text("utf-8").endswith(f"\n- {kept}\n")


async def test_nothing_is_kept_when_nothing_was_said_for_the_agents(a):
    assert "Say it in one go" in (await ask(a, "Remember for my agents that..."))[0]
    profile = a.desk.root / "profile.md"
    assert not profile.exists() or "- that" not in profile.read_text("utf-8")


def test_one_folder_that_is_in_use_does_not_keep_the_others(a, monkeypatch):
    old = []
    for name in ("contract-reader", "red-team"):
        folder = a.desk.take(agents.BY_NAME[name], [("a.txt", b"x")])
        old.append(folder.rename(folder.with_name("2020-01-01 000000")))
    real = agents.shutil.rmtree

    def rmtree(folder):
        if folder == old[0]:
            raise PermissionError
        real(folder)

    monkeypatch.setattr(agents.shutil, "rmtree", rmtree)
    with pytest.raises(PermissionError):
        a.desk.tidy()
    assert old[0].exists() and not old[1].exists()


async def test_a_key_in_the_name_of_a_picture_is_hidden(a):
    agent = agents.BY_NAME["contract-reader"]
    a.desk.take(agent, [("sk-abcdefghijklmnopqrstuv.png", PNG)])
    _, looks = await a.desk.files(agent)
    assert "[key hidden]" in looks[0]["text"] and "sk-abc" not in looks[0]["text"]


async def test_a_reader_that_is_stopped_with_much_to_say_does_not_hang(tmp_path, monkeypatch):
    real = asyncio.create_subprocess_exec
    code = "import sys,time; sys.stdout.write('x' * 5_000_000); sys.stdout.flush(); time.sleep(60)"

    async def spawn(exe, *_, **how):
        return await real(exe, "-c", code, **how)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(agents, "READ_WAIT", 0.5)
    async with asyncio.timeout(10):
        assert "too long" in (await agents._read_apart(tmp_path / "a.pdf"))["error"]


@pytest.mark.parametrize("how", ["texted", "call"])
async def test_a_limited_phone_changes_nothing_the_agents_know(a, conn, trusted_phone, how):
    said, profile = "tell my agents that I moved", a.desk.root / "profile.md"
    await ask(a, said, verified=False, **{how: True})
    assert "I moved" in profile.read_text("utf-8")  # a phone that is not limited may
    set_state(conn, "phone.limited", "1")
    assert (await ask(a, "undo that", verified=False, **{how: True}))[0] == LAREE_UNVERIFIED
    assert (await ask(a, "tell my agents that I left", verified=False, **{how: True}))[0] == LAREE_UNVERIFIED
    assert profile.read_text("utf-8") == agents.PROFILE + "- I moved\n"
    set_state(conn, "phone.limited", "0")
    assert (await ask(a, "undo that", verified=False, **{how: True}))[0] == "Okay, taken back."


async def test_sent_files_that_cannot_be_used_are_not_in_the_way_later(a):
    agent = agents.BY_NAME["contract-reader"]
    good = a.desk.take(agent, [("good.txt", b"GOOD")])
    bad = a.desk.take(agent, [("bad.png", b"no picture")])
    with pytest.raises(agents.Unusable, match="send it anew"):
        await a.desk.files(agent, bad)
    assert not bad.exists() and (await a.desk.files(agent))[0] == {"good.txt": "GOOD"}
    put(a, agent.name, "mine.pdf", "no pdf")  # the owner's own file: that is not the fault of the one sent
    with pytest.raises(agents.Unusable) as e:
        await a.desk.files(agent)
    assert agents.DROPPED not in str(e.value) and good.exists()


async def test_the_last_files_sent_count_also_when_the_clock_was_put_back(a, monkeypatch):
    agent, clock = (
        agents.BY_NAME["contract-reader"],
        [datetime(2027, 1, 1, 1, 50), datetime(2027, 1, 1, 1, 10)],
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    monkeypatch.setattr(agents, "datetime", Clock)
    a.desk.take(agent, [("old.txt", b"OLD")])
    clock.pop(0)
    a.desk.take(agent, [("new.txt", b"NEW")])
    assert (await a.desk.files(agent))[0] == {"new.txt": "NEW"}


async def test_a_photo_that_cannot_be_opened_is_dropped_and_its_name_not_used_again(a, monkeypatch):
    agent = agents.BY_NAME["contract-reader"]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, 1, 9)

    def refused(_):
        raise PermissionError

    monkeypatch.setattr(agents, "datetime", Clock)
    sent = a.desk.take(agent, [("a.png", PNG)])
    with monkeypatch.context() as m, pytest.raises(agents.Unusable, match="send it anew"):
        m.setattr(agents.Path, "read_bytes", refused)
        await a.desk.files(agent, sent)
    assert not sent.exists()
    a.desk.take(agent, [("b.txt", b"GOOD")])  # in the same second
    assert (await a.desk.files(agent))[0] == {"b.txt": "GOOD"}


async def test_only_what_was_sent_too_much_is_dropped(a):
    agent = agents.BY_NAME["contract-reader"]
    big = "x" * (agents.MAX_FILES - 10)
    put(a, agent.name, "z.txt", big + "x" * 20)
    sent = a.desk.take(agent, [("a.txt", b"SENT")])
    with pytest.raises(agents.Unusable) as e:  # the owner's own is too much by itself
        await a.desk.files(agent, sent)
    assert agents.DROPPED not in str(e.value) and sent.exists()
    put(a, agent.name, "z.txt", big)
    more = a.desk.take(agent, [("b.txt", b"y" * 20)])
    with (
        open(more / "b.txt", "rb"),  # by another program: Windows then neither renames nor deletes it
        pytest.raises(agents.Unusable, match="send it anew"),
    ):
        await a.desk.files(agent, more)
    assert more.exists()
    assert set((await a.desk.files(agent))[0]) == {"z.txt", "a.txt"}  # out of use, though not deleted yet
    a.desk.dropped.clear()  # Ahmad started again
    assert set((await a.desk.files(agent))[0]) == {"z.txt", "a.txt"}


async def test_a_limited_call_cannot_say_yes_to_what_the_agents_should_know(a, conn, trusted_phone):
    await ask(a, "pause autonomy")
    await ask(a, "tell my agents that I moved")
    (waiting,) = a.gate.waiting()
    set_state(conn, "phone.limited", "1")
    a.open = ("approval", waiting)
    assert (await ask(a, "yes", verified=False, call=True))[0] == YES_UNVERIFIED
    assert a.gate.waiting() == [waiting]
    a.open = ("approval", waiting)
    await ask(a, "yes")
    assert "- I moved\n" in (a.desk.root / "profile.md").read_text("utf-8")
