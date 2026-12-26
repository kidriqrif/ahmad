"""The small skills: sums, dice, a coin, a random number, the news, notes read back, and "what can you do"."""

import asyncio
import re
import time

import httpx
import pytest

from ahmad import skills, small
from ahmad.intents import normalise
from ahmad.policy import Action, Gate


def m(said):
    return skills.match(normalise(said), raw=said)


@pytest.mark.parametrize(
    ("said", "answer"),
    [
        ("What is 12 times 7?", "That's 84."),
        ("what's 100 divided by 8", "That's 12.5."),
        ("what is 15 percent of 80", "That's 12."),
        ("calculate 2 plus 3 times 4", "That's 14."),
        ("what is 9 squared", "That's 81."),
        ("how much is 1,000 minus 1", "That's 999."),
        ("what is 7 x 6", "That's 42."),
        ("what is 5 divided by 0", "That's dividing by zero, which has no answer."),
        ("what is 10 to the power of 30", "That's too big for me to say out loud."),
        ("what is 99999999 to the power of 99999999", None),
        ("what is (2 plus 3) times 4", "That's 20."),
        ("work out 3.5 times 2", "That's 7."),
        ("what is -8 to the power of 0.5", "That's -2.828427."),
        ("what is (-8) to the power of 0.5", None),  # a complex number is no answer
        ("what is (-8) to the power of 0.5 mod 3", None),  # and must not raise TypeError
        (  # far past what a float can hold
            "what is 1000000.0 to the power of 33 times 1000000.0 to the power of 33"
            " minus 1000000.0 to the power of 33 times 1000000.0 to the power of 33",
            "That's 0.",
        ),
    ],
)
def test_a_spoken_sum(said, answer):
    assert small.calc(said) == answer


@pytest.mark.parametrize(
    "said",
    [
        "what is the time",
        "what is 2024",
        "what's 5 pm",
        "what is __import__('os')",
        "what is 2 plus",
        "what is the capital of France",
        "what is 1 plus 1 and then open notepad",
    ],
)
def test_what_is_not_a_sum_is_left_alone(said):
    assert small.calc(said) is None


def test_the_sum_is_a_skill_and_the_time_is_still_the_time():
    assert m("what is 12 times 7").kind == "read.calc"
    assert m("what is the time").kind == "read.time"
    assert m("what's the weather like").kind == "read.weather"


@pytest.mark.parametrize(
    ("said", "target"),
    [
        ("roll a dice", "dice"),
        ("Roll two dice", "dice"),
        ("roll a die", "dice"),
        ("flip a coin", "coin"),
        ("heads or tails", "coin"),
        ("pick a number between 5 and 9", "number"),
        ("random number", "number"),
    ],
)
def test_chance_requests(said, target):
    a = m(said)
    assert (a.kind, a.target) == ("read.random", target)


def test_chance_stays_inside_its_limits():
    for _ in range(200):
        assert small.number(9, 5).split()[-1].rstrip(".") in {"5", "6", "7", "8", "9"}
    assert "makes" in small.dice(2) and small.dice(1).startswith("You rolled a ")
    assert (
        len(re.findall(r"\d+", small.dice(500))) == small.MAX_DICE + 1
    )  # capped; the last number is the sum
    assert small.coin() in {"Heads.", "Tails."}
    assert m("pick a number between 1 and 3").details == {"low": 1, "high": 3}


REAL = httpx.AsyncClient
FEED = """<?xml version="1.0"?><rss><channel><title>World</title>
<item><title><![CDATA[Rivers rise &amp; fall]]></title></item>
<item><title>Second story.</title></item><item><title>Third</title></item>
<item><title>Fourth</title></item><item><title>Fifth</title></item><item><title>Sixth</title></item>
</channel></rss>"""


def feed(monkeypatch, text=FEED, status=200, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(str(request.url))
        return httpx.Response(status, text=text)

    monkeypatch.setattr(
        skills.httpx, "AsyncClient", lambda **kw: REAL(transport=httpx.MockTransport(handler))
    )


async def test_the_news_is_read_from_the_feed(settings, conn, monkeypatch):
    seen = []
    feed(monkeypatch, seen=seen)
    sk = skills.Skills(settings, conn, None)
    out = await sk.news(Action("read.news"))
    assert out == "The top headlines: Rivers rise & fall. Second story. Third. Fourth. Fifth."
    assert seen == [settings.ahmad_news_url] and m("what's in the news").kind == "read.news"


def stream(monkeypatch, parts):
    """The feed arrives as `parts` (an async generator function), so a test can make it huge or stall."""
    monkeypatch.setattr(
        skills.httpx,
        "AsyncClient",
        lambda **kw: REAL(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=parts()))
        ),
    )


async def test_a_huge_feed_is_cut_at_the_cap_and_not_downloaded(settings, conn, monkeypatch):
    piece = b"<item><title>Big story</title></item>" + b" " * 60_000
    sent = []

    async def parts():
        while True:  # never ends: only the cap can stop the read
            sent.append(len(piece))
            yield piece

    stream(monkeypatch, parts)
    out = await skills.Skills(settings, conn, None).news(Action("read.news"))
    assert out == "The top headlines: Big story. Big story. Big story. Big story. Big story."
    assert skills.NEWS_BYTES <= sum(sent) <= skills.NEWS_BYTES + 2 * len(piece)


async def test_a_feed_that_stalls_is_given_up_on(settings, conn, monkeypatch):
    monkeypatch.setattr(skills, "NEWS_WAIT", 0.1)

    async def parts():
        yield b"<item><title>One</title></item>"
        await asyncio.Event().wait()  # then silence: httpx's per-phase timeout would never fire

    stream(monkeypatch, parts)
    with pytest.raises(skills.Failed, match="news just now"):
        await skills.Skills(settings, conn, None).news(Action("read.news"))


async def test_a_hostile_feed_cannot_hold_up_the_core(settings, conn, monkeypatch):
    for hostile in ("<item " * 60_000, "<item><title>" * 30_000, "<item>" + "<title>" * 60_000):
        feed(monkeypatch, text=hostile)
        t = time.perf_counter()
        with pytest.raises(skills.Failed, match="headlines"):
            await skills.Skills(settings, conn, None).news(Action("read.news"))
        assert time.perf_counter() - t < 1
    assert skills._TITLE.findall(FEED) == [
        "<![CDATA[Rivers rise &amp; fall]]>",
        "Second story.",
        "Third",
        "Fourth",
        "Fifth",
        "Sixth",
    ]


async def test_headlines_are_plain_text(settings, conn, monkeypatch):
    feed(monkeypatch, text="<item><title>Floods\x1b[31m hit\x07 \u202etown\x00 &#8238;now</title></item>")
    out = await skills.Skills(settings, conn, None).news(Action("read.news"))
    assert out == "The top headlines: Floods [31m hit town now."


async def test_headlines_are_said_but_not_kept_in_the_history_a_model_is_sent(
    settings, conn, brains, monkeypatch
):
    from ahmad.assistant import Assistant

    feed(monkeypatch)
    a = Assistant(settings, conn, brains)
    spoken = [line async for line in a.hear("what's in the news", True)]
    assert "Rivers rise" in spoken[0]
    assert [line async for line in a.hear("thanks", True)]  # sent to a model with the history
    assert not any("Rivers" in str(b.seen) or "Rivers" in str(a.history) for b in brains.values())


async def test_the_news_needs_a_secure_address_and_a_feed(settings, conn, monkeypatch):
    sk = skills.Skills(settings.model_copy(update={"ahmad_news_url": "http://example.com/rss"}), conn, None)
    with pytest.raises(skills.Failed, match="secure"):
        await sk.news(Action("read.news"))
    sk = skills.Skills(settings, conn, None)
    feed(monkeypatch, text="<html>not a feed</html>")
    with pytest.raises(skills.Failed, match="headlines"):
        await sk.news(Action("read.news"))
    feed(monkeypatch, status=500)
    with pytest.raises(skills.Failed, match="news just now"):
        await sk.news(Action("read.news"))


async def test_the_notes_are_read_back_newest_first(settings, conn):
    sk = skills.Skills(settings, conn, None)
    gate = Gate(conn, settings.ahmad_home / "autonomy.yaml")
    sk.register(gate)
    assert (await gate.run(m("read my notes"))).text == "You haven't made any notes yet."
    for note in ("make a note that the wifi is slow", "make a note call dad", "make a note buy milk"):
        await gate.run(skills.match(normalise(note), raw=note))
    out = (await gate.run(m("read my notes"))).text
    assert out == "Your latest notes: buy milk. call dad. the wifi is slow."
    assert (await gate.run(m("what's on my to do list"))).text == "Your to-do list is empty."  # not the notes


async def test_what_can_you_do(settings, conn):
    sk = skills.Skills(settings, conn, None)
    gate = Gate(conn, settings.ahmad_home / "autonomy.yaml")
    sk.register(gate)
    assert m("what are your capabilities").kind == m("what else can you do").kind == "read.help"
    assert m("what can you do about my back") is None
    out = await gate.run(m("what can you do"))
    assert out.status == "ran" and "draft replies" in out.text and "Just ask." in out.text


def test_a_tiny_answer_is_said_in_full():
    assert small.calc("what is 1/2000000") == "That's 0.0000005."
    assert small.calc("what is 1 over 100000") == "That's 0.00001."
    assert small.calc("what is 1/20000000000") == "That's too small for me to say out loud."
    assert small.calc("what is 5 minus 5") == "That's 0."


@pytest.mark.parametrize(
    ("said", "answer"),
    [
        ("0.1 plus 0.2 minus 0.3", "0"),
        ("20.10 minus 19.99 minus 0.11", "0"),
        ("1.1 * 100 - 110", "0"),
        ("1 / 3", "0.333333"),
        ("(1.0041667**60)**10", "12.119625"),
        ("1/1000000000", "0.000000001"),
        ("10 / 4", "2.5"),
        ("2 ** 0.5", "1.414214"),
    ],
)
def test_sums_are_worked_out_exactly(said, answer):
    assert small.calc(f"what is {said}") == f"That's {answer}."


@pytest.mark.parametrize(
    "said", ["((0.1**100)**5)**0.5", "(0.1**100)**100", "((0.1**100)**100)/((0.1**100)**100)"]
)
def test_what_is_too_small_to_work_out_is_never_said_to_be_zero(said):
    assert small.calc(f"what is {said}") in (None, "That's too small for me to say out loud.")


@pytest.mark.parametrize("base", ["0.1", "1.000001"])
def test_a_power_of_a_power_of_a_power_is_quick(base):
    started = time.monotonic()
    small.calc(f"what is ((({base} ** 100) ** 100) ** 100) ** 100")
    assert time.monotonic() - started < 1
