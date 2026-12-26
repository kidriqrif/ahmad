import io
import zipfile

import httpx
import pytest

from ahmad import laree
from ahmad.assistant import NO_LAREE, ON_IT, Assistant
from ahmad.intents import normalise
from ahmad.policy import Action
from ahmad.speakable import speakable

LOOK = laree.Laree.look  # conftest replaces it for every test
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


async def test_what_is_broken_is_named_also_in_the_brief(a, monkeypatch):
    monkeypatch.setattr(laree.Laree, "look", LOOK)
    demo = laree.SITES["The demo"]
    runs = [("Backup", "failure"), ("CI", "success"), ("Backup", "failure"), ("Backup", "success")]
    a.skills.laree.transport = github(runs, down=[demo])
    words, failing = await a.skills.laree.look()
    assert failing == ["Backup", "The demo"]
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
    words, _ = await a.skills.laree.look()
    assert "jobs could not be checked" in words and "changes could not be checked" in words


async def test_a_written_piece_is_saved_whole_and_a_follow_up_sees_it(a, brains, settings):
    piece = "# Meet Laree!\n\n" + "One. Two. Three. Four. Five. Six.\n" * 20
    brains["claude"].reply = f"I wrote a post. Two. Three. Four. Five.\n{laree.DRAFT_MARK}\n{piece}"
    said, private = await ask(a, "write a post for laree")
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
    assert (await ask(a, "who works for laree"))[1] is True
    assert "Mei" in str(brains["claude"].seen[-1])
    await ask(a, "and what else", texted=True)  # the answer that saw the notes is not shown to a text
    assert "who works for laree" not in str(brains["claude"].seen[-1][-2:])


def test_a_new_paragraph_is_no_sentence_of_its_own():
    assert speakable("One thing.\n\nAnother \nthing.") == "One thing. Another. thing."
