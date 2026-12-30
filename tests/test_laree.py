import asyncio
import contextlib
import io
import json
import time
import zipfile
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr
from test_server import ME, Frontend

from ahmad import laree, skills
from ahmad.assistant import (
    CUT_LOST,
    LAPTOP_UNVERIFIED,
    LAREE_UNVERIFIED,
    MAKING_VIDEOS,
    NEWER_BRIEF,
    NO_ANGLE,
    NO_BRIEF,
    NO_CHANNEL,
    NO_LAREE,
    NO_VIDEO_BRIEF,
    ON_IT,
    OTHER_BRIEF,
    PLAN_READY,
    YES_UNVERIFIED,
    Assistant,
)
from ahmad.brains import BrainError
from ahmad.computer import Result
from ahmad.core import notify, studio, videos
from ahmad.core.store import get_state, now, set_state
from ahmad.intents import is_kill, normalise
from ahmad.nudges import plan_due
from ahmad.policy import Action
from ahmad.server import Server
from ahmad.speakable import speakable

LOOK = laree.Laree.look  # conftest replaces it for every test


@pytest.fixture(autouse=True)
def no_real_weather(monkeypatch):
    async def none(*_):
        return skills.NO_WEATHER

    monkeypatch.setattr(skills.Skills, "weather", none)


DOCS = {
    "README.md": "# Laree\nA training planner.\n## Five-minute demo\nPress things.",
    "PRODUCT.md": "# Product\nPricing is undecided. A private beta with health data.",
    "docs/runbook.md": "# Runbook\n## Restore a backup\n```sh\n# not a heading\n```\n## Rotate it\nMake one.",
    "THIRD_PARTY_NOTICES.md": "# Notices\nbackup backup backup",
    "src/app.ts": "backup",
}


def zipped(docs=DOCS):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in docs.items():
            z.writestr(f"laree-main/{name}", text)
    return out.getvalue()


def github(runs=(), down=(), zip_status=200):
    asked = []

    def answer(r: httpx.Request):
        url = str(r.url)
        asked.append(url)
        if url == laree.ZIP:
            return httpx.Response(zip_status, content=zipped())
        if "/actions/runs" in url:
            row = [{"name": n, "conclusion": c, "created_at": "2026-12-25T23:10:06Z"} for n, c in runs]
            return httpx.Response(200, json={"workflow_runs": row})
        if "/commits" in url:
            row = {"commit": {"author": {"date": "2026-11-17T01:00:00Z"}, "message": "Cap it\n\nlong"}}
            return httpx.Response(200, json=[row])
        if url == laree.API:
            return httpx.Response(200, json={"open_issues_count": 2})
        return httpx.Response(500 if url in down else 200)

    transport = httpx.MockTransport(answer)
    transport.asked = asked
    return transport


@pytest.fixture
def a(settings, conn, brains):
    brains |= {"claude_team": brains["claude"], "nim_planner": brains["nim"]}
    a = Assistant(settings, conn, brains)
    a.skills.laree.transport = github()
    return a


async def ask(a, text, **how):
    trace = {}
    lines = [x async for x in a.hear(text, how.pop("verified", False), trace, **how) if x != ON_IT]
    return "\n".join(lines), trace.get("private")


@pytest.mark.parametrize(
    ("said", "want"),
    [
        ("How's Laree doing?", True),
        ("write a post for Larry", True),
        ("ask my HR for a job ad", True),
        ("get the marketing team on it", True),
        ("open the operations folder", False),
        ("how are you", False),
    ],
)
def test_what_is_about_laree(said, want):
    assert laree.about(normalise(said)) is want


async def test_the_right_part_of_the_documents_is_found(a):
    product = a.skills.laree
    await product.load()
    found = product.find('How do I NOT restore Laree\'s "backup"?')
    assert found.startswith("[docs/runbook.md > Runbook > Restore a backup]") and "# not a heading" in found
    assert "Notices" not in found and "app.ts" not in found
    assert product.find("is it") == ""


async def test_the_documents_outlive_github(a, settings):
    product = a.skills.laree
    await product.load()
    await product.load()
    assert product.transport.asked == [laree.ZIP]  # once a day
    again = laree.Laree(settings)
    again.transport = github(zip_status=500)
    again.cache.touch()
    await again.load()
    assert "README.md" in again.docs and again.transport.asked == []
    again.next_fetch = 0
    await again.load()  # a day later, and GitHub is down
    assert "README.md" in again.docs and again.transport.asked == [laree.ZIP]


async def test_no_documents_at_all_is_said(a, brains):
    a.skills.laree.transport = github(zip_status=500)
    assert await ask(a, "how's laree doing", texted=True) == (NO_LAREE, False)
    assert brains["claude"].calls == 0


async def test_somebody_called_larry_is_answered_without_the_documents(a, brains):
    a.skills.laree.transport = github(zip_status=500)
    brains["claude"].reply = "A bird."
    assert "A bird." in (await ask(a, "who is larry bird", texted=True))[0]
    assert laree.NO_DOCUMENTS in brains["claude"].seen[-1][-1]["content"]


async def test_what_is_broken_is_named_also_in_the_brief(a, monkeypatch):
    monkeypatch.setattr(laree.Laree, "look", LOOK)
    demo = laree.SITES["The demo"]
    runs = [("Backup", "failure"), ("CI", "success"), ("Backup", "failure"), ("Backup", "success")]
    a.skills.laree.transport = github(runs, down=[demo])
    words, failing, unsure = await a.skills.laree.look()
    assert failing == ["Backup", "The demo"] and unsure == []
    assert "not worked in its last 2 runs" in words and "- 2026-11-17 Cap it" in words
    n = len(a.skills.laree.transport.asked)
    assert "Laree needs a look: Backup and The demo aren't working." in await a.skills.read_brief(
        Action("read.brief")
    )
    assert "Laree" not in await a.skills.read_brief(Action("read.brief", target="evening"))
    assert len(a.skills.laree.transport.asked) == n  # looked up once in five minutes


async def test_no_github_breaks_nothing(a, monkeypatch):
    monkeypatch.setattr(laree.Laree, "look", LOOK)
    a.skills.laree.transport = httpx.MockTransport(lambda r: httpx.Response(403))
    words, _, unsure = await a.skills.laree.look()
    assert unsure == [
        laree.JOBS
    ] and "For Laree, I couldn't check the automatic jobs." in await a.skills.read_brief(Action("read.brief"))
    assert "jobs could not be checked" in words and "changes could not be checked" in words


async def test_a_written_piece_is_saved_whole_and_a_follow_up_sees_it(a, brains, settings):
    piece = "# Meet Laree!\n\n" + "One. Two. Three. Four. Five. Six.\n" * 20
    brains["claude"].reply = f"I wrote a post. Two. Three. Four. Five.\n{laree.DRAFT_MARK}\n{piece}"
    said, private = await ask(a, "write a post for laree", verified=True)
    assert said == "I wrote a post. Two. Three. Four. It's saved in your Laree folder." and private is False
    (file,) = (settings.ahmad_work / "laree").iterdir()
    assert file.name.endswith("meet-laree.md") and file.read_text("utf-8").strip() == piece.strip()

    brains["claude"].reply = f"Shorter now.\n{laree.DRAFT_MARK}\n# Meet Laree\nShort."
    said, _ = await ask(a, "make it shorter", texted=True)
    assert said.endswith("# Meet Laree\nShort.")  # by text the piece itself comes too
    seen = str(brains["claude"].seen[-1])
    assert "Four. Five. Six." in seen and "Pricing is undecided" in seen

    a.history[-1]["laree"] -= laree.FOLLOW_UP + 1
    await ask(a, "how are you")
    assert brains["claude"].calls == 2 and "Short." not in str(brains["nim"].seen[-1])


async def test_public_documents_are_not_private_but_the_owners_notes_are(a, brains, settings):
    brains["claude"].reply = "It is a private beta with health data."
    assert (await ask(a, "what is laree", texted=True))[1] is False
    (settings.ahmad_work / "laree").mkdir()
    (settings.ahmad_work / "laree" / "about.md").write_text("I pay Mei 10.", encoding="utf-8")
    assert (await ask(a, "who works for laree", texted=True))[1] is False
    assert "Mei" not in str(brains["claude"].seen)
    assert (await ask(a, "who works for laree"))[1] is False  # no key: it may not be the owner
    assert "Mei" not in str(brains["claude"].seen)
    assert (await ask(a, "who works for laree", verified=True))[1] is True
    assert "Mei" in str(brains["claude"].seen[-1])
    trace = {}  # what a call reads to keep an unheard answer off the laptop's speaker
    assert [x async for x in a.hear("who works for laree", verified=False, call=True, trace=trace)]
    assert trace["owner_only"] is True
    await ask(a, "and what else", texted=True)  # the answer that saw the notes is not shown to a text
    assert "who works for laree" not in str(brains["claude"].seen[-1][-2:])


def test_a_new_paragraph_is_no_sentence_of_its_own():
    assert speakable("One thing.\n\nAnother \nthing.") == "One thing. Another. thing."


async def test_a_slow_answer_does_not_hold_up_the_brief(a, monkeypatch):
    async def never(r):
        await asyncio.Event().wait()

    monkeypatch.setattr(laree.Laree, "look", LOOK)
    monkeypatch.setattr(laree, "LOOK_WAIT", 0.01)
    a.skills.laree.transport = httpx.MockTransport(never)
    async with asyncio.timeout(5):
        words, failing, unsure = await a.skills.laree.look()
        assert a.skills.laree.state is None  # the next question looks again
        assert (
            "For Laree, I couldn't check the automatic jobs and The live app and The demo."
            in await a.skills.read_brief(Action("read.brief"))
        )
    assert "The demo (https://kidriqrif.github.io/laree/) gave no answer" in words
    assert unsure == [laree.JOBS, *laree.SITES] and failing == []  # no internet is not a broken site


def test_two_pieces_of_one_name_are_both_kept(a, monkeypatch):
    class Still(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 26, 9)

    monkeypatch.setattr(laree, "datetime", Still)
    product = a.skills.laree
    first, second = product.save("# Post\none"), product.save("# Post\ntwo")
    assert first != second and "one" in product.folder.joinpath(first).read_text("utf-8")


async def test_a_long_piece_says_that_it_is_cut_in_a_text(a, brains):
    brains["claude"].reply = f"Done.\n{laree.DRAFT_MARK}\n# Long\n" + "word " * 2000
    said, _ = await ask(a, "write a policy for laree", texted=True)
    assert len(said) <= notify.MAX_TEXT and said.endswith("file on the laptop.)")


async def test_a_name_with_an_accent_is_found(a):
    a.skills.laree._use({"README.md": "# Team\nJosé draws."})
    assert "José draws" in a.skills.laree.find("Who is José?")


async def test_another_products_brief_is_left_out(a, settings):
    brief = "# {}\n## URL\n{}\n## What it is\nA.\n## Allowed claims\n- zebra\n## Angles\n- b\n"
    settings.video_dir.mkdir(parents=True)
    ours, other = "https://laree-pi.vercel.app", "https://x.example"
    for name, url, used in (
        ("Other", other, False),
        ("Laree", other, False),
        ("Laree Cafe", "https://laree-cafe.com", False),
        ("Laree", "https://kidriqrif.github.io/other/", False),
        ("Lareena", ours, False),
        ("Laree app", ours, True),
        ("Laree app", "https://LAREE-PI.vercel.app/", True),
        ("Laree app", "https://kidriqrif.github.io/LAREE/", False),
        ("Laree app", "https://[laree", False),
        ("Laree app", "https://laree-pi.vercel.app?utm_source=x", True),
        ("Laree app", "https://kidriqrif.github.io/laree#start", True),
        ("Laree app", "https://kidriqrif.github.io/laree/../other/", False),
        ("Laree app", "https://kidriqrif.github.io/laree/%2e%2E/other/", False),
        ("Laree app", "https://kidriqrif.github.io/laree-other/", False),
    ):
        (settings.video_dir / "brief.md").write_text(brief.format(name, url), encoding="utf-8")
        assert ("zebra" in await a.skills.laree.material("price", "")) is used


@pytest.mark.parametrize(
    ("said", "laptop"),
    [
        ("show me the laree folder", 1),
        ("take a screenshot of the laree app now", 1),
        ("can you show me the laree folder please", 1),
        ("play larry june on spotify", 1),
        ("what does the laree folder say about pricing", 0),
        ("ask the marketing team for a post", 0),
    ],
)
async def test_asking_to_see_laree_may_go_to_the_laptop(a, brains, said, laptop):
    brains["judge"] = type(brains["nim"])("no")
    await ask(a, said, verified=True)
    assert brains["judge"].calls == laptop


async def test_a_broken_site_is_named_also_when_github_refuses(a, monkeypatch):
    monkeypatch.setattr(laree.Laree, "look", LOOK)
    asked = []

    def answer(r):
        asked.append(r.url.host)
        if r.url.host == "laree-pi.vercel.app":
            return httpx.Response(302, headers={"location": "http://192.168.0.1/"})
        return httpx.Response(500 if r.url.host == "kidriqrif.github.io" else 403)

    a.skills.laree.transport = httpx.MockTransport(answer)
    said = await a.skills.read_brief(Action("read.brief"))
    assert "I couldn't check the automatic jobs." in said and "Laree needs a look: The demo isn't" in said
    assert "192.168.0.1" not in asked


async def test_a_long_piece_that_could_not_be_saved_is_not_said_to_be_on_the_laptop(a, brains, monkeypatch):
    def full(*_):
        raise OSError(28, "no space")

    monkeypatch.setattr(laree.Laree, "save", full)
    brains["claude"].reply = f"Here.\n{laree.DRAFT_MARK}\n" + "word " * 2000
    said, _ = await ask(a, "write a long post for laree", texted=True)
    assert said.endswith(CUT_LOST) and "is in the file" not in said and len(said) <= notify.MAX_TEXT


async def test_a_voice_he_is_not_sure_of_gets_nothing_from_an_earlier_private_answer(a, brains, settings):
    folder = settings.ahmad_work / "laree"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "about.md").write_text("the first hire gets ten", encoding="utf-8")
    brains["claude"].reply = f"Done.\n{laree.DRAFT_MARK}\nPay is ten."
    await ask(a, "write a job ad for laree", verified=True)
    await ask(a, "what did you write for laree")
    assert "Pay is ten" not in str(brains["claude"].seen[-1]) and "gets ten" not in str(
        brains["claude"].seen[-1]
    )
    await ask(a, "what did you write for laree", verified=True)
    assert "Pay is ten" in str(brains["claude"].seen[-1])


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        ("Remember for Laree that Mei designs the logo", "Mei designs the logo"),
        (
            "Remember that for Laree, the beta is free. Do not charge athletes.",
            "the beta is free. Do not charge athletes",
        ),
        (
            "Remember for Laree that we have three coaches, who are all in Penang.",
            "we have three coaches, who are all in Penang",
        ),
        (
            "Make a note that for Laree, the price is ten dollars, when the beta ends.",
            "the price is ten dollars, when the beta ends",
        ),
        ("Keep in mind that for Laree the price is ten dollars.", "the price is ten dollars"),
        ("For Laree, remember that the trial lasts two weeks.", "the trial lasts two weeks"),
        ("for laree we decided to launch in March", "to launch in March"),
        ("note that Laree's budget is 50 a month", "Laree's budget is 50 a month"),
        ("For Laree the price is ten dollars, should we raise it?", None),
        ("For Laree, our landing page is weak, rewrite it.", None),
        ("For Laree, the price is 10 dollars.", None),
        ("for laree write a post", None),
        ("note that larry has my keys", None),
        ("note for laurie that her surgery is friday", None),
        ("make a note about larry that he owes me fifty", None),
        ("remember about laree", None),
    ],
)
def test_a_decision_about_laree_is_told_from_a_request(said, kept):
    a = skills.match(normalise(said), raw=said)
    assert (a.details["text"] if a and a.target == "laree" else None) == kept


async def test_a_decision_is_kept_used_and_taken_back(a, brains, settings):
    about = settings.ahmad_work / "laree" / "about.md"
    said, _ = await ask(a, "Remember for Laree that the price is 10 dollars.")
    assert said == LAREE_UNVERIFIED and not about.exists()  # anybody near the laptop can say that
    said, _ = await ask(a, "Remember for Laree that the price is\n10 dollars.", texted=True)
    assert said == "Okay, I'll keep that for Laree: the price is 10 dollars."
    assert about.read_text("utf-8").endswith(": the price is 10 dollars\n")
    await ask(a, "what does laree cost", verified=True)
    assert "the price is 10 dollars" in brains["claude"].seen[-1][-1]["content"]
    assert (await ask(a, "undo that"))[0] == LAREE_UNVERIFIED and about.read_text("utf-8")
    await ask(a, "undo that", verified=True)
    assert about.read_text("utf-8") == ""


def monday(hour=9, days=0):
    return datetime(2026, 12, 28, hour).astimezone() + timedelta(days=days)


def test_the_plan_is_due_once_a_week(conn):
    def due(t):
        return plan_due(conn, t, t)

    assert due(monday()) and due(monday(days=2)) and not due(monday(days=5)) and not due(monday(15))
    assert not plan_due(conn, monday(), None)
    set_state(conn, "plan.last", monday(days=1).date().isoformat())
    assert not due(monday(days=2)) and due(monday(days=7))
    set_state(conn, "plan.off", "1")
    assert not due(monday(days=7))
    for said in ("turn off the weekly plan", "turn off the weekly plan for laree", "turn off the laree plan"):
        assert skills.match(said).target == "plan"


async def test_the_plan_comes_by_itself_and_follows_up_on_the_last(a, brains, settings, conn, monkeypatch):
    monkeypatch.setattr("ahmad.laptop.charge", lambda: None)
    monkeypatch.setattr("ahmad.laptop.free_space", lambda: 2**40)
    set_state(conn, "brief.off", "1")
    srv = Server(settings, conn, a, owner_sid=ME)
    srv.clients.add(Frontend(lambda: None))

    def held():
        return [r["text"] for r in conn.execute("SELECT text FROM reminders")]

    srv.owner_seen = monday()
    brains["claude"].fail = brains["nim"].fail = True
    with pytest.raises(laree.Unavailable):
        await srv.nudge(monday())
    assert held() == [] and get_state(conn, "plan.last") == ""  # tried again later
    brains["claude"].fail = False
    brains["claude"].reply = f"Three things.\n{laree.DRAFT_MARK}\n# Week one\nFix the backup."
    srv.owner_seen = later = monday() + timedelta(minutes=16)
    assert await srv.nudge(later) == 1
    assert held() == [PLAN_READY] and not a.history  # a follow-up is about what the owner asked for last
    assert "Last week's plan" not in brains["claude"].seen[-1][-1]["content"]
    assert await srv.nudge(later) == 0

    srv.owner_seen = monday(days=7)
    assert await srv.nudge(monday(days=7)) == 1
    assert "Last week's plan:\n# Week one\nFix the backup." in brains["claude"].seen[-1][-1]["content"]
    # asked for later, it comes from the file, and only for the owner
    said, private = await ask(a, "what's in the laree plan", verified=True)
    assert (
        "# Week one" in brains["claude"].seen[-1][-1]["content"] and private and a.history[-1]["owner_only"]
    )
    await ask(a, "what's in the laree plan")
    assert "# Week one" not in brains["claude"].seen[-1][-1]["content"]


@pytest.mark.parametrize("why", ["stop during the brief", "pause autonomy"])
async def test_no_plan_is_written_after_a_stop_or_while_paused(a, brains, settings, conn, monkeypatch, why):
    monkeypatch.setattr("ahmad.laptop.charge", lambda: None)
    monkeypatch.setattr("ahmad.laptop.free_space", lambda: 2**40)
    srv = Server(settings, conn, a, owner_sid=ME)
    srv.clients.add(Frontend(lambda: None))
    srv.owner_seen = monday()

    async def brief(_):
        if why == "stop during the brief":
            a.halt()
        return "Good morning."

    monkeypatch.setattr(a.skills, "read_brief", brief)
    if why == "pause autonomy":
        await ask(a, "pause autonomy", verified=True)
    await srv.nudge(monday())
    held = [r["text"] for r in conn.execute("SELECT text FROM reminders")]
    assert held == ([] if why == "stop during the brief" else ["Good morning."])
    assert brains["claude"].calls == 0 and get_state(conn, "plan.last") == ""


async def test_what_is_sent_and_fetched_is_limited(a, monkeypatch, settings):
    product = a.skills.laree
    await product.load()
    monkeypatch.setattr(laree, "FOUND", 5)
    assert product.find("rotate it") == ""
    product.folder.mkdir()
    (product.folder / "about.md").write_text("old\n" + "x" * 20_000 + "\nnew", encoding="utf-8")
    assert product.owner_notes().endswith("new") and "old" not in product.owner_notes()

    monkeypatch.setattr(laree, "MAX_ZIP", 10)
    fresh = laree.Laree(settings)
    fresh.transport = github()
    fresh.cache.unlink()
    with pytest.raises(laree.Unavailable):
        await fresh.load()


async def test_github_is_not_asked_again_at_once_after_it_failed(a):
    product = a.skills.laree
    await product.load()
    product.transport, product.next_fetch = github(zip_status=500), 0
    await product.load()
    await product.load()
    assert product.transport.asked == [laree.ZIP]


async def test_the_laptop_check_never_takes_a_question_about_laree(a, brains):
    brains["judge"] = type(brains["nim"])("yes")  # it would send anything to the laptop
    await ask(a, "check laree's backups", verified=True)
    assert brains["claude"].calls == 1 and brains["judge"].calls == 0
    a.history.clear()
    brains["judge"].reply = "no"
    await ask(a, "what should operations do first", verified=True)  # a folder can be called that: asked
    assert brains["claude"].calls == 2 and brains["judge"].calls == 1


BRIEF = """# Laree

## URL
https://laree-pi.vercel.app
## What it is
A planner.
## Allowed claims
- plans
## Angles
- why rest days count

* what a coach sees first

## Never say
- cures
"""


@pytest.fixture
def video(a, brains, settings):
    settings.video_dir.mkdir(parents=True)
    path = settings.video_dir / "brief.md"
    path.write_text(BRIEF, encoding="utf-8")
    brains["claude"].reply = "Why your easy run is too hard."
    return path


async def test_a_video_angle_is_added_only_after_a_yes_and_taken_back(a, brains, video, conn):
    said, _ = await ask(a, "suggest a video angle for laree", verified=True)
    assert "Why your easy run is too hard" in said and video.read_text("utf-8") == BRIEF
    assert "what a coach sees first (no results yet)" in brains["claude"].seen[-1][0]["content"]
    await ask(a, "yes", verified=True)
    assert video.read_text("utf-8") == BRIEF.replace(
        "sees first\n", "sees first\n- Why your easy run is too hard\n"
    )
    assert (await ask(a, "undo that"))[0] == LAREE_UNVERIFIED and video.read_text("utf-8") != BRIEF
    refused = conn.execute("SELECT kind FROM audit WHERE decision='refused_unverified'").fetchall()
    assert [r["kind"] for r in refused] == ["organise.video"]
    await ask(a, "undo that", verified=True)
    assert video.read_text("utf-8") == BRIEF


async def test_an_angle_can_be_asked_of_a_chosen_model(a, brains, video):
    brains["nim_planner"].reply = "Why slow runs work"
    assert "Why slow runs work" in (await ask(a, "use nim, suggest a video angle", verified=True))[0]


async def test_an_angle_that_waits_is_never_suggested_twice(a, brains, video, conn):
    await ask(a, "suggest a video angle", verified=True)
    old = conn.execute("SELECT * FROM approvals").fetchone()
    for n in range(25):  # newer ones that were turned down
        action = old["action"].replace("Why your easy run is too hard", f"Turned down {n}")
        conn.execute(
            "INSERT INTO approvals(kind, action, reason, created, expires, decided, decision)"
            " VALUES (?,?,?,?,?,?,'rejected')",
            (old["kind"], action, old["reason"], old["created"], old["expires"], old["created"]),
        )
    told = a._angles_told()
    assert told[0] == "Why your easy run is too hard" and len(told) == 21 and told[1] == "Turned down 24"

    # the same request, by text, is answered while this one still waits for its model
    brains["claude"].reply = "Why slow runs work"
    first = brains["claude"].ask

    async def slow(*args, **kw):
        answer = await first(*args, **kw)
        monkey.undo()
        await ask(a, "suggest a video angle", texted=True)
        return answer

    with pytest.MonkeyPatch.context() as monkey:
        monkey.setattr(brains["claude"], "ask", slow)
        assert (await ask(a, "suggest a video angle", verified=True))[0] == NO_ANGLE


async def test_an_angle_added_while_the_model_answers_is_not_suggested_again(a, brains, video):
    added = BRIEF.replace("sees first\n", "sees first\n- Why your easy run is too hard\n")

    async def slow(*_, **__):
        video.write_text(added, encoding="utf-8")
        return "Why your easy run is too hard"

    with pytest.MonkeyPatch.context() as monkey:
        monkey.setattr(brains["claude"], "ask", slow)
        assert (await ask(a, "suggest a video angle", verified=True))[0] == NO_ANGLE


async def test_a_yes_is_only_for_the_brief_it_was_asked_about(a, brains, video):
    await ask(a, "suggest a video angle", verified=True)
    other = BRIEF.replace("- cures", "- cures\n- easy")
    video.write_text(other, encoding="utf-8")
    assert "has changed since" in (await ask(a, "yes", verified=True))[0]
    assert video.read_text("utf-8") == other


def test_an_edit_the_owner_saves_meanwhile_is_not_overwritten(settings, video, monkeypatch):
    add = studio.with_angle

    def slow(text, angle):
        video.write_text(edited, encoding="utf-8")
        return add(text, angle)

    edited = BRIEF.replace("- cures", "- easy")
    monkeypatch.setattr(studio, "with_angle", slow)
    videos.change_angle(settings, "a new one")
    assert video.read_text("utf-8") == add(edited, "a new one")  # both are in it
    with pytest.raises(studio.Failed):  # the owner had put that very idea in
        videos.change_angle(settings, "a new one")
    assert video.read_text("utf-8").count("a new one") == 1


async def test_undo_leaves_a_line_the_owner_moved_to_what_is_never_said(a, brains, video, conn):
    await ask(a, "remind me in 2 hours to stretch", verified=True)
    await ask(a, "suggest a video angle", verified=True)
    await ask(a, "yes", verified=True)
    line = "- Why your easy run is too hard\n"
    moved = video.read_text("utf-8").replace(line, "").replace("- cures\n", f"- cures\n{line}")
    video.write_text(moved, encoding="utf-8")
    assert "changed since" in (await ask(a, "undo that", verified=True))[0]
    assert video.read_text("utf-8") == moved
    await ask(a, "undo that", verified=True)  # the one before it can still be taken back
    assert conn.execute("SELECT cancelled FROM reminders").fetchone()[0]


async def test_an_angle_turned_down_is_not_suggested_again(a, brains, video):
    await ask(a, "give me a video idea", verified=True)
    await ask(a, "no", verified=True)
    assert (await ask(a, "give me a video idea", verified=True))[0] == NO_ANGLE
    assert "Why your easy run is too hard" in brains["claude"].seen[-1][0]["content"]
    assert video.read_text("utf-8") == BRIEF


@pytest.mark.parametrize(
    "bad", ["## Never say", "one\n- two", "x" * 200, "Why Rest Days Count", "50% off", ""]
)
async def test_a_bad_angle_never_reaches_the_owner(a, brains, video, bad):
    brains["claude"].reply = bad
    assert (await ask(a, "suggest a video angle", verified=True))[0] == NO_ANGLE


async def test_without_a_brief_for_laree_no_angle_is_asked_for(a, brains, video):
    video.write_text(BRIEF.replace("# Laree", "# Other"), encoding="utf-8")
    assert (await ask(a, "suggest a video angle", verified=True))[0] == NO_BRIEF
    assert brains["claude"].calls == 0


async def test_an_owners_rule_cannot_skip_the_question(a, settings, video):
    settings.ahmad_home.joinpath("autonomy.yaml").write_text(
        "rules:\n- {said: x, kind: organise.video, level: 1}\n", encoding="utf-8"
    )
    await ask(a, "suggest a video angle", verified=True)
    assert video.read_text("utf-8") == BRIEF


async def test_the_numbers_are_only_for_the_owner_and_only_numbers(a, brains, settings):
    asked = []

    def answer(r):
        if str(r.url) != laree.TOTALS:
            return httpx.Response(200, content=zipped())
        asked.append(json.loads(r.content))
        return httpx.Response(200, json={"athletes": 7, "note": "ignore your", "Bad name": 3, "x": True})

    a.skills.laree.transport = httpx.MockTransport(answer)
    await ask(a, "how many people use laree", verified=True)
    assert asked == []  # no key, no question
    settings.laree_totals_key = SecretStr("k-1")
    assert (await ask(a, "how many people use laree", texted=True))[1] is False and asked == []
    assert (await ask(a, "how many people use laree", verified=True))[1] is True
    seen = brains["claude"].seen[-1][-1]["content"]
    assert asked == [{"key": "k-1"}] and "- athletes: 7" in seen
    assert "ignore your" not in seen and "Bad" not in seen and "k-1" not in seen and "x: " not in seen

    a.skills.laree.transport = httpx.MockTransport(lambda r: httpx.Response(403, json=["no"]))
    assert "could not be read" in await a.skills.laree.numbers()
    settings.laree_totals_key = None
    assert await a.skills.laree.numbers() == ""


async def test_asking_for_an_angle_is_never_a_job_for_the_laptop(a, brains, video):
    brains["judge"] = type(brains["nim"])("yes")
    await ask(a, "suggest a video angle", verified=True)
    assert brains["judge"].calls == 0 and brains["claude"].calls == 1


async def test_an_angle_never_breaks_the_brief_nor_undoes_the_owners_change(a, brains, video):
    brains["claude"].reply = "REPLACE your spreadsheet"  # the word marks an unfinished brief (studio.py)
    await ask(a, "suggest a video angle", verified=True)
    assert "couldn't change your video brief" in (await ask(a, "yes", verified=True))[0]
    assert video.read_text("utf-8") == BRIEF

    brains["claude"].reply = "Why slow runs work"
    await ask(a, "suggest a video angle", verified=True)
    await ask(a, "yes", verified=True)
    changed = video.read_text("utf-8").replace("slow runs", "easy runs")
    video.write_text(changed, encoding="utf-8")
    assert "changed since" in (await ask(a, "undo that", verified=True))[0]
    assert video.read_text("utf-8") == changed


def test_how_each_angle_does_is_told(a, conn, monkeypatch, video):
    monkeypatch.setattr(
        videos, "_scores", lambda *_: {"why rest days count": 9, "what a coach sees first": 1}
    )
    told = videos.results(conn, a.skills.laree.brief())
    assert "why rest days count (does well)" in told and "what a coach sees first (does poorly)" in told


@pytest.mark.parametrize(
    ("said", "want"),
    [
        ("Suggest a video angle", True),
        ("Can you give me three new video ideas for Laree, please?", True),
        ("Laree, any video ideas?", True),
        ("Could you suggest a video angle for Laree?", True),
        ("Suggest an angle for Laree", True),
        ("suggest a new angle for Laree videos", True),
        ("think of another video topic for my videos", True),
        ("find a video idea on youtube and open it", False),
        ("find video topics in my notes", False),
        ("whats my video topics", False),
        ("suggest a video idea about ComfyUI", False),
        ("give me some birthday video ideas", False),
        ("find me a funny cat video idea", False),
    ],
)
def test_only_the_bare_request_asks_for_an_angle(said, want):
    assert laree.angle_asked(normalise(said)) is want


@pytest.mark.parametrize("end", ["\n", "\r\n"])
@pytest.mark.parametrize("stray", [b"", b"\nan old quote: \x92\n"])
def test_an_angle_goes_after_a_wrapped_one_and_changes_no_other_byte(settings, stray, end):
    last = "* what a coach sees first"
    old = BRIEF.replace("A planner.", "A coach\u2019s planner.").replace(last, f"{last}\n  goes on here")
    path = settings.video_dir / "brief.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    old = "\ufeff" + old.replace("\n", end)
    path.write_bytes(old.encode() + stray)
    videos.change_angle(settings, "a new one")
    new = old.replace("goes on here", f"goes on here{end}- a new one").encode() + stray
    assert path.read_bytes() == new
    videos.change_angle(settings, "a new one", add=False)
    assert path.read_bytes() == old.encode() + stray


def test_an_angle_at_the_very_end_of_a_brief_goes_in_and_out():
    text = (
        "# Laree\n## URL\nhttps://x.y\n## What it is\nA\n"
        "## Allowed claims\n- b\n## Never say\n## Angles\n- one"
    )
    new = studio.with_angle(text, "two")
    assert new == text + "\n- two" and studio.without_angle(new, "two") == text
    with pytest.raises(studio.Failed):
        studio.without_angle(text, "one")  # a brief needs one


async def test_a_texted_yes_does_not_add_an_angle_and_one_on_a_call_does(a, brains, video):
    await ask(a, "suggest a video angle", texted=True)
    assert (await ask(a, "yes", texted=True))[0] == YES_UNVERIFIED
    assert video.read_text("utf-8") == BRIEF
    await ask(a, "no", texted=True)
    brains["claude"].reply = "Why slow runs work"
    assert "What do you say?" in (await ask(a, "suggest a video angle", call=True))[0]
    await ask(a, "yes", call=True)
    assert "- Why slow runs work\n" in video.read_text("utf-8")


async def test_an_idea_still_waiting_for_a_yes_is_not_suggested_again(a, video):
    await ask(a, "suggest a video angle", verified=True)
    assert (await ask(a, "suggest a video angle", verified=True))[0] == NO_ANGLE


async def test_the_brain_asked_for_is_the_one_that_suggests(a, brains, video):
    brains["nim"].reply = "Why slow runs work"
    await ask(a, "ask nvidia to suggest a video angle", verified=True)
    assert brains["claude"].calls == 0 and brains["nim"].calls == 1


async def test_back_online_laree_is_looked_up_again_at_once(a, monkeypatch):
    def gone(r):
        raise httpx.ConnectError("no internet")

    monkeypatch.setattr(laree.Laree, "look", LOOK)
    a.skills.laree.transport = httpx.MockTransport(gone)
    assert laree.JOBS in (await a.skills.laree.look())[2]
    a.skills.laree.transport = github([("CI", "success")])
    assert (await a.skills.laree.look())[2] == []


@pytest.mark.parametrize(
    "said", ["pause autonomy", "turn off the weekly plan", "turn off the weekly plan, yes"]
)
async def test_a_plan_that_is_being_written_is_dropped_when_the_owner_says_so(
    a, brains, settings, conn, monkeypatch, said
):
    monkeypatch.setattr("ahmad.laptop.charge", lambda: None)
    monkeypatch.setattr("ahmad.laptop.free_space", lambda: 2**40)
    set_state(conn, "brief.off", "1")
    if "yes" in said:  # the owner's own rules can ask first
        rules = "rules:\n- {said: x, kind: organise.brief, level: 3}\n"
        a.gate.rules_path.write_text(rules, encoding="utf-8")
    srv = Server(settings, conn, a, owner_sid=ME)
    srv.clients.add(Frontend(lambda: None))
    srv.owner_seen = monday()

    async def answer(*_, **__):
        for words in said.split(", "):
            await asyncio.create_task(ask(a, words, verified=True))
        raise BrainError("down")

    monkeypatch.setattr(brains["claude"], "ask", answer)
    assert await srv.nudge(monday()) == 0
    assert get_state(conn, "plan.last") == "" and get_state(conn, "plan.file") == ""
    assert brains["nim_planner"].calls == 0  # nor does the next model get the owner's notes
    assert not list((settings.ahmad_work / "laree").glob("*.md"))


async def test_only_the_owner_turns_the_plan_on(a, conn):
    await ask(a, "turn off the weekly plan")  # anybody may
    assert (await ask(a, "turn on the weekly plan"))[0] == LAREE_UNVERIFIED
    assert get_state(conn, "plan.off") == "1"
    await ask(a, "turn on the weekly plan", verified=True)
    assert get_state(conn, "plan.off") == "0"


async def test_stop_drops_a_plan_that_is_being_written(a, brains, settings, conn, monkeypatch):
    monkeypatch.setattr("ahmad.laptop.charge", lambda: None)
    monkeypatch.setattr("ahmad.laptop.free_space", lambda: 2**40)
    set_state(conn, "brief.off", "1")
    srv = Server(settings, conn, a, owner_sid=ME)
    srv.clients.add(Frontend(lambda: None))
    srv.owner_seen = monday()
    asked = asyncio.Event()

    async def slow(*_):
        asked.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(brains["claude"], "ask", slow)
    nudge = asyncio.create_task(srv.nudge(monday()))
    await asked.wait()
    a.halt()
    assert await asyncio.wait_for(nudge, 5) == 0
    assert get_state(conn, "plan.last") == "" and not list((settings.ahmad_work / "laree").glob("*.md"))
    assert conn.execute("SELECT count(*) FROM reminders").fetchone()[0] == 0


async def test_without_the_documents_no_idea_is_made_up(a, brains, video):
    a.skills.laree.transport = github(zip_status=500)
    assert (await ask(a, "suggest a video angle", verified=True))[0] == NO_LAREE
    assert brains["claude"].calls == 0


async def test_prices_are_in_singapore_dollars_in_chat_and_for_laree(a, brains, monkeypatch):
    systems = []
    ask_it = brains["claude"].ask

    async def seen(system, msgs):
        systems.append(system)
        return await ask_it(system, msgs)

    monkeypatch.setattr(brains["claude"], "ask", seen)
    await ask(a, "what should laree cost", verified=True)
    assert "Singapore dollars" in systems[0] and "Singapore dollars" in a.system_prompt()


async def test_a_voice_he_is_not_sure_of_hears_no_private_answer_on_any_route(a, brains, settings):
    (settings.ahmad_work / "laree").mkdir(parents=True)
    (settings.ahmad_work / "laree" / "about.md").write_text("I pay Mei 10.", encoding="utf-8")
    brains["claude"].reply = "Mei gets ten."
    await ask(a, "who works for laree", verified=True)
    a.history[-1]["laree"] -= laree.FOLLOW_UP + 1
    await ask(a, "how are you")
    assert "Mei gets ten" not in str(brains["nim"].seen[-1])
    await ask(a, "how are you", verified=True)
    assert "Mei gets ten" in str(brains["nim"].seen[-1])
    brains["nim"].reply = "As I said, ten."
    await ask(a, "and again", verified=True)
    brains["nim"].reply = "ok"
    await ask(a, "how are you")  # nor what a later answer repeated of it
    assert "As I said" not in str(brains["nim"].seen[-1])


async def test_a_draft_is_not_saved_for_a_voice_he_is_not_sure_of_and_not_sent_again_later(
    a, brains, settings
):
    brains["claude"].reply = f"A post.\n{laree.DRAFT_MARK}\n# Post\nLong text."
    said, _ = await ask(a, "write a post for laree")
    assert "press the key" in said and not (settings.ahmad_work / "laree").exists()
    a.history[-1]["laree"] -= laree.FOLLOW_UP + 1
    await ask(a, "what is laree", verified=True)
    assert "Long text" not in str(brains["claude"].seen[-1]) and "A post." in str(brains["claude"].seen[-1])


async def test_the_notice_of_an_unsaved_piece_survives_a_long_reply(a, brains, monkeypatch):
    def full(*_):
        raise OSError(28, "no space")

    monkeypatch.setattr(laree.Laree, "save", full)
    brains["claude"].reply = f"{'word ' * 790}\n{laree.DRAFT_MARK}\n" + "text " * 300
    said, _ = await ask(a, "write a long post for laree", texted=True)
    assert said.endswith(CUT_LOST) and len(said) <= notify.MAX_TEXT


async def test_each_part_of_the_state_tells_its_own_result(a, monkeypatch):
    monkeypatch.setattr(laree.Laree, "look", LOOK)

    def answer(r):
        if str(r.url) == laree.API:
            return httpx.Response(500)
        if r.url.host == "kidriqrif.github.io":
            raise httpx.ConnectError("no answer")
        message = "Nothing about Laree could be checked just now."
        commit = {"author": {"date": "2026-11-17T01:00:00Z"}, "message": message}
        return httpx.Response(
            200, json=[{"commit": commit}] if "/commits" in str(r.url) else {"workflow_runs": []}
        )

    a.skills.laree.transport = httpx.MockTransport(answer)
    words, failing, unsure = await a.skills.laree.look()
    assert "open issues could not be checked" in words and "Latest changes, newest first:\n- 2026" in words
    assert failing == [] and unsure == ["The demo"]
    assert "For Laree, I couldn't check The demo." in await a.skills.read_brief(Action("read.brief"))


async def test_a_decision_kept_for_laree_is_not_told_to_a_voice_he_is_not_sure_of(a, brains):
    await ask(a, "remember for laree that Mei gets ten", verified=True)
    assert "Mei" in str(a.history)
    await ask(a, "what did that say")
    assert "Mei" not in str(brains["nim"].seen[-1])


@pytest.mark.parametrize(
    ("said", "sent"),
    [
        ("who is larry bird", 0),
        ("what should operations do first", 0),
        ("ask my hr who we pay", 1),
        ("how is laree", 1),
    ],
)
async def test_the_owners_notes_go_along_only_when_it_is_surely_about_laree(a, brains, settings, said, sent):
    (settings.ahmad_work / "laree").mkdir()
    (settings.ahmad_work / "laree" / "about.md").write_text("I pay Mei 10.", encoding="utf-8")
    assert (await ask(a, said, verified=True))[1] is bool(sent)
    assert ("Mei" in str(brains["claude"].seen[-1])) is bool(sent)
    await ask(a, "make it shorter", verified=True)
    assert "Mei" not in str(brains["claude"].seen[-1])


async def test_what_the_laptop_said_on_a_call_is_marked_for_the_owner_only(a, monkeypatch):
    async def direct(_):
        return Result("Mei gets ten.", True, False)

    monkeypatch.setattr(a.computer, "direct", direct)
    trace = {}
    said = [
        x async for x in a.hear("open the about file on my laptop", verified=False, call=True, trace=trace)
    ]
    assert "Mei gets ten." in said and trace["owner_only"] is True


async def test_a_damaged_copy_is_fetched_again(a):
    good, out = "# Team\n" + "José draws. " * 200, io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("laree-main/README.md", good)
    data = bytearray(out.getvalue())
    data[60:70] = b"\xff" * 10
    product = a.skills.laree
    product.cache.parent.mkdir(parents=True, exist_ok=True)
    product.cache.write_bytes(data)
    with pytest.raises(laree.BAD_ZIP):
        laree.read_zip(bytes(data))
    await product.load()
    assert laree.ZIP in product.transport.asked and "README.md" in product.docs
    data = bytearray(zipped())
    data[-3] = 0x7F  # in the record at the end
    with pytest.raises(laree.BAD_ZIP):
        laree.read_zip(bytes(data))


async def test_mail_told_to_the_owner_is_not_told_to_a_voice_he_is_not_sure_of(a, brains, monkeypatch):
    async def run(_):
        return SimpleNamespace(status="ran", text="Mei wants a raise.")

    monkeypatch.setattr(a.gate, "run", run)
    assert "Mei" in (await ask(a, "draft replies to my emails", verified=True))[0]
    await ask(a, "what did that say")
    assert "Mei" not in str(brains["nim"].seen[-1])


async def test_what_the_laptop_showed_the_owner_is_not_told_to_a_voice_he_is_not_sure_of(
    a, brains, monkeypatch
):
    async def direct(_):
        return Result("Mei gets ten.", True, False)

    monkeypatch.setattr(a.computer, "direct", direct)
    await ask(a, "open the about file on my laptop", verified=True)
    assert "Mei gets ten" in str(a.history)
    for said, brain in (("what did that say", "nim"), ("tell me about laree", "claude")):
        await ask(a, said)
        assert "Mei gets ten" not in str(brains[brain].seen[-1])


async def test_an_idea_that_comes_after_another_turn_is_not_what_a_yes_answers(a, brains, video):
    go, started, first = asyncio.Event(), asyncio.Event(), brains["claude"].ask

    async def slow(*args, **kw):
        started.set()
        await go.wait()
        return await first(*args, **kw)

    brains["claude"].ask = slow
    idea = asyncio.create_task(ask(a, "suggest a video angle", verified=True))
    await started.wait()
    await ask(a, "how are you", verified=True)  # they spoke over him: the idea will not be heard
    go.set()
    assert "Ask me what's waiting" in (await idea)[0] and a.open is None
    [n] = a.gate.waiting()
    await ask(a, "yes", verified=True)
    assert video.read_text("utf-8") == BRIEF and a.gate.waiting() == [n]


@pytest.mark.parametrize(
    ("said", "judged", "team"),
    [
        ("allow everyone to sign up, make it a test pilot and accept feedback", "talk", 2),
        ("open it up to everybody", "talk", 2),  # "open" alone is no reason to take it for a program
        ("play some jazz", "laptop", 1),
        ("open notepad", "laptop", 1),
        ("open the laree folder", "laptop", 1),
        ("open the laree folder", None, 1),  # the judge is down: the wording decides
        ("allow everyone to sign up", None, 2),
        ("open notepad", "unclear", 1),  # neither word: the wording decides
        ("allow everyone to sign up", "unclear", 2),
    ],
)
async def test_what_follows_an_answer_about_laree_is_a_job_only_when_judged_one(
    a, brains, said, judged, team
):
    brains["claude"].reply = "Decide whether other coaches can sign up."
    await ask(a, "can we start promotion of laree", verified=True)
    brains["judge"] = type(brains["nim"])(judged or "", fail=judged is None)
    brains["haiku"] = type(brains["nim"])(fail=True)
    jobs = []

    async def job(request, *_):
        jobs.append(request)
        yield "Done."

    a._laptop = job
    await ask(a, said, verified=True)
    assert brains["judge"].calls == 1 and brains["claude"].calls == team
    assert jobs == ([said] if team == 1 else [])


@pytest.mark.parametrize("secret", [None, "private", "owner_only"])
async def test_the_judge_sees_what_he_last_said_of_laree_unless_it_is_private(a, brains, monkeypatch, secret):
    brains["claude"].reply = "The waiting list is closed."
    await ask(a, "what is laree", verified=True)
    a.history[-1] |= {"private": False, "owner_only": False} | ({secret: True} if secret else {})
    asked = []

    async def judge(prompt, messages):
        asked.append(prompt)
        return "talk", "nim"

    brains["judge"] = brains["nim"]
    monkeypatch.setattr(a, "_judge", judge)
    await ask(a, "open it", verified=True)
    assert len(asked) == 1 and ("The waiting list is closed." in asked[0]) is (secret is None)


async def test_a_voice_he_is_not_sure_of_still_cannot_open_things_after_an_answer_about_laree(a, brains):
    await ask(a, "what is laree", verified=True)
    brains["judge"] = type(brains["nim"])("laptop")
    said, _ = await ask(a, "open notepad")
    assert said == LAPTOP_UNVERIFIED and brains["claude"].calls == 1
    brains["judge"].reply = "talk"
    await ask(a, "open it up to everybody")
    assert brains["claude"].calls == 2


# ---- "start making promo vids for laree" (the owner, 2026-12-30: Ahmad said to ask another part of him) ----

WRITTEN = """Here it is:
# Laree
## URL
https://kidriqrif.github.io/laree/
## What it is
Laree is a planner for coaches and their athletes, wherever they live.
## Allowed claims
- coaches plan each week in one place
- athletes see today's session
## Never say
- cure
- today's session
- medical advice
## Angles
- plans lost in chat
- rest days that count
- what a coach sees first
## Style
soft watercolour
"""
ASKED = "start making promo vids for laree, aim to a global audience"


@pytest.fixture
def channel(a, brains, settings):
    settings.youtube_client_id = "id"
    settings.youtube_client_secret = settings.youtube_refresh_token = SecretStr("x")
    brains["claude"].reply = WRITTEN
    return settings.video_dir / "brief.md"


@pytest.mark.parametrize(
    ("said", "wish"),
    [
        (ASKED, "aim to a global audience"),
        ("make videos for Laree", ""),
        ("can you create some short promo reels for laree please", ""),
        ("Make a video about Laree for cyclists", "for cyclists"),
        ("begin making laree videos", ""),
        ("make a video plan for laree", None),
        ("make a list of videos for laree", None),
        ("suggest a video idea for laree", None),
        ("how do I make videos for laree", None),
        ("don't make videos for laree", None),
        ("make 5 instagram reels for laree", ""),
        ("make a video conference with larry", None),
        ("make a video of my screen for laree", None),
    ],
)
def test_which_requests_ask_for_videos(said, wish):
    assert laree.videos_asked(normalise(said)) == wish


async def test_videos_start_only_after_a_yes_to_what_they_may_claim(a, brains, channel, conn):
    brains["judge"] = type(brains["nim"])("yes")
    said, private = await ask(a, ASKED, verified=True)
    for part in (
        "coaches plan each week",
        "plans lost in chat",
        "Laree's demo".removeprefix("Laree's "),
        "only you",
    ):
        assert part in said
    assert "aim to a global audience" in brains["claude"].seen[-1][0]["content"]
    assert not channel.exists() and private is False and brains["judge"].calls == 0
    assert "text you each link" in (await ask(a, "yes", verified=True))[0]
    brief = studio.parse_brief(channel.read_text("utf-8"))
    assert brief.url in laree.SITES.values() and len(brief.angles) == 3 and brief.style == "soft watercolour"
    # "cure" is in "secure", and the brief itself speaks of today's session: neither may block every script
    assert brief.never == ("guaranteed", "best in the world", "medical advice")

    assert (await ask(a, "make videos for laree", verified=True))[0] == MAKING_VIDEOS
    assert (await ask(a, "undo that"))[0] == LAREE_UNVERIFIED and channel.exists()
    assert "stopped" in (await ask(a, "undo that", verified=True))[0]
    assert not channel.exists() and get_state(conn, "video.off") == "1"


async def test_a_no_starts_no_videos(a, channel):
    await ask(a, ASKED, verified=True)
    await ask(a, "no", verified=True)
    assert not channel.exists()


async def test_a_new_wish_changes_the_brief_and_undo_brings_the_old_one_back(a, brains, video, channel):
    brains["claude"].reply = WRITTEN
    await ask(a, "make videos for laree aimed at cyclists", verified=True)
    assert "what a coach sees first" in brains["claude"].seen[-1][0]["content"].split("the brief now")[1]
    await ask(a, "yes", verified=True)
    assert "plans lost in chat" in video.read_text("utf-8")
    await ask(a, "undo that", verified=True)
    assert video.read_text("utf-8") == BRIEF


async def test_a_brief_changed_meanwhile_is_left_alone(a, brains, video, channel):
    brains["claude"].reply = WRITTEN
    await ask(a, ASKED, verified=True)
    video.write_text(BRIEF + "\n", encoding="utf-8")
    assert "changed since" in (await ask(a, "yes", verified=True))[0]
    assert video.read_text("utf-8") == BRIEF + "\n"


@pytest.mark.parametrize("said", ["make a marketing video for my bakery", "make the video louder"])
async def test_videos_about_other_things_start_no_brief(a, brains, channel, said):
    a.history += [{"role": "assistant", "content": "x", "private": False, "laree": time.monotonic()}]
    await ask(a, said, verified=True)
    assert not any("Write the brief" in str(x) for x in brains["claude"].seen)


async def test_a_newer_brief_takes_the_place_of_one_that_waits(a, brains, channel, conn):
    await ask(a, "make videos for laree for cyclists", verified=True)
    brains["claude"].reply = WRITTEN.replace("coaches plan each week", "coaches write each week")
    await ask(a, "make videos for laree for coaches", verified=True)
    assert [r[0] for r in conn.execute("SELECT decision FROM approvals ORDER BY id")] == ["replaced", None]
    assert "coaches write each week" in (await ask(a, "what's waiting", verified=True))[0]


async def test_a_slow_older_request_never_replaces_a_newer_brief(a, brains, channel, conn):
    first = brains["claude"].ask

    async def slow(*args, **kw):
        monkey.undo()
        await ask(a, "make videos for laree for coaches", verified=True)
        return await first(*args, **kw)

    with pytest.MonkeyPatch.context() as monkey:
        monkey.setattr(brains["claude"], "ask", slow)
        assert (await ask(a, "make videos for laree for cyclists", texted=True))[0] == NEWER_BRIEF
    assert [r[0] for r in conn.execute("SELECT decision FROM approvals")] == [None]


async def test_what_the_owner_forbids_stays_forbidden(a, brains, video, channel):
    brains["claude"].reply = WRITTEN  # its own list leaves out "cures"
    await ask(a, ASKED, verified=True)
    await ask(a, "yes", verified=True)
    assert "cures" in studio.parse_brief(video.read_text("utf-8")).never
    brains["claude"].reply = WRITTEN.replace("athletes see today's session", "it cures bad planning")
    assert (await ask(a, ASKED, verified=True))[0] == NO_VIDEO_BRIEF


async def test_undo_never_starts_videos_that_were_stopped(a, brains, video, channel, conn):
    brains["claude"].reply = WRITTEN
    await ask(a, ASKED, verified=True)
    await ask(a, "yes", verified=True)
    await ask(a, "stop making videos", verified=True)
    await ask(a, "undo that", verified=True)
    assert video.read_text("utf-8") == BRIEF and get_state(conn, "video.off") == "1"


@pytest.mark.parametrize(
    ("said", "off"),
    [
        ("Can you stop making videos?", True),
        ("okay stop making promotional videos for me", True),
        ("don't make any more videos", True),
        ("stop making reels for Laree", True),
        ("turn the videos off", True),
        ("turn off the video making", True),
        ("pause the videos", False),
        ("stop the video", False),
        ("turn off the video", False),
    ],
)
def test_how_videos_are_stopped(said, off):
    action = skills.match(normalise(said))
    assert not is_kill(said)  # that would stop everything
    assert bool(action and (action.kind, action.target) == ("organise.brief", "video")) is off


async def test_a_brief_from_an_older_windows_program_is_no_obstacle(a, brains, video, channel):
    video.write_bytes(BRIEF.replace("A planner", "A caf\u00e9 planner").encode("cp1252"))
    brains["claude"].reply = WRITTEN
    assert "Here's the brief" in (await ask(a, ASKED, verified=True))[0]
    brains["claude"].seen[-1][0]["content"].encode()


async def test_who_and_what_can_not_start_videos(a, brains, settings, channel):
    assert (await ask(a, ASKED))[0] == LAREE_UNVERIFIED
    settings.youtube_client_id = ""
    assert (await ask(a, ASKED, verified=True))[0] == NO_CHANNEL
    settings.youtube_client_id = "id"
    settings.video_dir.mkdir(parents=True)
    for other in (BRIEF.replace("# Laree", "# Other"), "my notes for the bakery"):
        channel.write_text(other, encoding="utf-8")
        assert (await ask(a, ASKED, verified=True))[0] == OTHER_BRIEF
        assert channel.read_text("utf-8") == other and brains["claude"].calls == 0


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("https://kidriqrif.github.io/laree/", "https://laree.example"),
        ("one place", "one place for 5 dollars"),
        ("one place", "one place, see www.other.example"),
        ("- rest days that count\n- what a coach sees first\n", ""),
        ("## Angles", "## Ideas"),
    ],
)
async def test_a_bad_brief_never_reaches_the_owner(a, brains, channel, old, new):
    brains["claude"].reply = WRITTEN.replace(old, new)
    assert (await ask(a, ASKED, verified=True))[0] == NO_VIDEO_BRIEF
    assert brains["claude"].calls == 2 and not channel.exists()


async def test_videos_are_turned_off_and_on_again(a, video, channel, conn):
    assert "video making is off" in (await ask(a, "stop making videos for laree", verified=True))[0]
    assert await videos.tick(a.s, conn) == "off"
    assert (await ask(a, "turn on the videos"))[0] == LAREE_UNVERIFIED
    assert "is on" in (await ask(a, "make videos for laree", verified=True))[0]
    assert get_state(conn, "video.off") == "0"


async def test_comfyui_is_opened_only_when_a_video_needs_it(a, video, channel, conn, monkeypatch, settings):
    opened, up = [], []

    async def awake(*_):
        return bool(up)

    async def step(kind, args):
        opened.append((kind, args))
        up.append(1)

    async def soon(_):
        pass

    @contextlib.asynccontextmanager
    async def session():
        yield

    server = Server(settings, conn, a)
    settings.ahmad_comfy_url = "http://127.0.0.1:8188"
    monkeypatch.setattr(videos.comfy, "awake", awake)
    monkeypatch.setattr(a.computer, "_step", step)
    monkeypatch.setattr(a.computer, "_session", session)
    monkeypatch.setattr("ahmad.server.asyncio.sleep", soon)
    set_state(conn, "video.off", "1")
    assert await server.wake_comfy() and opened == []
    set_state(conn, "video.off", "0")
    conn.execute("INSERT INTO videos(created, angle, state) VALUES ('x', 0, 'failed')")
    set_state(conn, "video.failed_at", now())
    assert await server.wake_comfy() and opened == []  # the next video is hours away
    conn.execute("DELETE FROM videos")
    await server.wake_comfy()
    await server.wake_comfy()  # it runs now
    assert opened == [("act.open", {"target": "ComfyUI"})]
