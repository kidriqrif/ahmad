"""The YouTube upload: what it sends, what it refuses, and that no secret or server text reaches a message.
Every request goes to a fake transport that plays Google's token and upload endpoints."""

import urllib.parse
from datetime import datetime

import httpx
import pytest
from pydantic import SecretStr

from ahmad.core import crosspost, oauth, youtube
from tests.test_freebusy import answers, browser, exchange_transport

CLIENT = "client-id-1.apps.example"
SECRET = "client-secret-SECRET-0123"  # noqa: S105  (a fake)
REFRESH = "refresh-token-SECRET-0123"
ACCESS = "access-token-SECRET-0123"
SESSION = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=abc"
UP = datetime.fromisoformat("2026-12-02T07:59:00+00:00")  # still December 1 for YouTube
CONFIGURED = {
    "youtube_client_id": CLIENT,
    "youtube_client_secret": SecretStr(SECRET),
    "youtube_refresh_token": SecretStr(REFRESH),
}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(youtube, "BACKOFF", 0)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "video.mp4"
    path.write_bytes(b"0123456789")
    return path


def fake(*, start=None, puts=(), seen=None):
    """Plays the token endpoint, the session start and the byte upload; `puts` answers the PUTs in order."""
    later = iter(puts)

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": ACCESS})
        if request.method == "POST":
            return start or httpx.Response(200, headers={"Location": SESSION})
        answer = next(later)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx.MockTransport(handler)


def done(video_id="abcDEF12345"):
    return httpx.Response(200, json={"id": video_id})


def table(*rows, **more):
    """YouTube's answer about a video; it leaves `rows` out when there is nothing to tell."""
    body = {"kind": "youtubeAnalytics#resultTable", **({"rows": rows} if rows else {}), **more}
    return httpx.Response(200, json=body)


def plays(answers, seen=None):
    """The token endpoint, then one answer per video."""

    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": ACCESS})
        if seen is not None:
            seen.append(request)
        answer = answers[request.url.params["filters"].removeprefix("video==")]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx.MockTransport(handler)


def test_it_is_configured_only_with_all_three_settings(settings):
    assert not youtube.configured(settings)
    s = settings.model_copy(update=CONFIGURED)
    assert youtube.configured(s)
    half = s.model_copy(update={"youtube_refresh_token": None})
    assert not youtube.configured(half)


def test_anything_but_the_three_words_means_private(settings):
    for given, want in (
        ("public", "public"),
        (" Unlisted ", "unlisted"),
        ("", "private"),
        ("everyone", "private"),
    ):
        assert youtube.privacy(settings.model_copy(update={"youtube_privacy": given})) == want


async def test_an_upload_says_it_is_made_by_ai_and_returns_the_id(settings, video):
    seen = []
    s = settings.model_copy(update=CONFIGURED)
    assert (
        await youtube.upload(
            s, video, "A <b>title</b>", "About", ["a", "<b>"], transport=fake(puts=[done()], seen=seen)
        )
        == "abcDEF12345"
    )
    start = next(r for r in seen if r.method == "POST" and r.url.host != "oauth2.googleapis.com")
    body = __import__("json").loads(start.content)
    assert body["snippet"]["title"] == "A btitle/b"  # angle brackets are dropped
    assert body["status"] == {
        "privacyStatus": "private",
        "selfDeclaredMadeForKids": False,
        "containsSyntheticMedia": True,
    }
    assert start.headers["authorization"] == f"Bearer {ACCESS}"
    assert start.headers["x-upload-content-length"] == "10"
    assert seen[-1].method == "PUT" and seen[-1].content == b"0123456789"


async def test_no_channel_is_a_fixed_reason_without_server_text(settings, video):
    error = {"error": {"errors": [{"reason": "youtubeSignupRequired", "message": f"SECRET {REFRESH}"}]}}
    s = settings.model_copy(update=CONFIGURED)
    with pytest.raises(oauth.Unreadable) as e:
        await youtube.upload(s, video, "t", "d", transport=fake(start=httpx.Response(403, json=error)))
    assert "no YouTube channel" in str(e.value) and REFRESH not in str(e.value)


@pytest.mark.parametrize("where", ["https://evil.example/steal", "http://www.googleapis.com/upload"])
async def test_the_token_never_goes_to_a_stranger_or_unencrypted(settings, video, where):
    seen = []
    bad = httpx.Response(200, headers={"Location": where})
    s = settings.model_copy(update=CONFIGURED)
    with pytest.raises(oauth.Unreadable):
        await youtube.upload(s, video, "t", "d", transport=fake(start=bad, seen=seen))
    assert all(r.url.host in ("oauth2.googleapis.com", "www.googleapis.com") for r in seen)
    assert all(r.url.scheme == "https" for r in seen)


async def test_a_strange_id_and_a_huge_file_are_refused(settings, video, monkeypatch):
    s = settings.model_copy(update=CONFIGURED)
    with pytest.raises(crosspost.MaybePosted):
        await youtube.upload(s, video, "t", "d", transport=fake(puts=[done("../x y")]))
    monkeypatch.setattr(youtube, "MAX_BYTES", 5)
    with pytest.raises(oauth.Unreadable, match="too big"):
        await youtube.upload(s, video, "t", "d", transport=fake())


async def test_a_dropped_upload_resumes_where_it_stopped(settings, video):
    seen = []
    puts = [
        httpx.Response(503),
        httpx.Response(308, headers={"Range": "bytes=0-3"}),  # the answer to "how much do you have"
        done(),
    ]
    s = settings.model_copy(update=CONFIGURED)
    assert await youtube.upload(s, video, "t", "d", transport=fake(puts=puts, seen=seen)) == "abcDEF12345"
    last = seen[-1]
    assert last.headers["content-range"] == "bytes 4-9/10" and last.content == b"456789"


async def test_a_refusal_is_not_retried(settings, video):
    seen = []
    s = settings.model_copy(update=CONFIGURED)
    with pytest.raises(oauth.Unreadable) as e:
        await youtube.upload(s, video, "t", "d", transport=fake(puts=[httpx.Response(400)], seen=seen))
    assert "HTTP 400" in str(e.value) and sum(r.method == "PUT" for r in seen) == 1


HALF_SENT = [
    httpx.Response(503),
    httpx.Response(308),
    httpx.Response(503),
    httpx.Response(308),
    httpx.Response(503),
    httpx.Response(308),
]
NEVER_CONNECTED = [httpx.ConnectError("down")] * 6  # nothing was sent, so it must stay retryable


@pytest.mark.parametrize("puts", [HALF_SENT, NEVER_CONNECTED])
async def test_a_file_that_never_goes_through_is_a_failure(settings, video, puts):
    s = settings.model_copy(update=CONFIGURED)
    with pytest.raises(oauth.Unreadable, match="did not take"):
        await youtube.upload(s, video, "t", "d", transport=fake(puts=puts))


LOST = httpx.ReadError("lost")


@pytest.mark.parametrize(
    "puts",
    [
        [LOST] * 6,  # no reply to any send or probe
        [httpx.Response(200, json={})],
        [LOST, LOST, httpx.Response(404)],  # a refusal after a lost reply
    ],
)
async def test_a_file_that_may_be_there_is_never_reported_as_a_plain_failure(settings, video, puts):
    s = settings.model_copy(update=CONFIGURED)
    with pytest.raises(crosspost.MaybePosted):
        await youtube.upload(s, video, "t", "d", transport=fake(puts=puts))


async def test_the_last_try_is_probed_too(settings, video):
    s = settings.model_copy(update=CONFIGURED)
    puts = [LOST] * 5 + [done()]
    assert await youtube.upload(s, video, "t", "d", transport=fake(puts=puts)) == "abcDEF12345"


async def test_an_empty_file_is_refused_before_anything_is_sent(settings, tmp_path):
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    s = settings.model_copy(update=CONFIGURED)
    with pytest.raises(oauth.Unreadable):
        await youtube.upload(s, empty, "t", "d", transport=fake())


def test_the_sign_in_saves_three_youtube_settings_and_prints_no_secret(tmp_path, capsys):
    env, seen, hits = tmp_path / "ahmad.env", [], []
    code = youtube._cmd_login(
        env,
        transport=exchange_transport(seen, answer=table()),
        ask=answers(CLIENT),
        ask_secret=answers(SECRET),
        open_url=browser(lambda q: [f"state={q['state'][0]}&code=the-code"], hits),
        wait=5,
    )
    assert code == 0
    assert env.read_text() == (
        f"YOUTUBE_CLIENT_ID={CLIENT}\nYOUTUBE_CLIENT_SECRET={SECRET}\nYOUTUBE_REFRESH_TOKEN=refresh-token-SECRET-0123\n"
    )
    out = capsys.readouterr().out
    assert all(x not in out for x in (SECRET, REFRESH, ACCESS, "the-code"))
    assert (
        set(hits[0]["scope"][0].split())  # two narrow ones: neither can change or delete a video
        == {f"https://www.googleapis.com/auth/youtube.{x}" for x in ("upload", "readonly")}
        and urllib.parse.urlsplit(hits[0]["redirect_uri"][0]).hostname == "127.0.0.1"
    )


def test_youtube_settings_already_there_are_never_replaced(tmp_path):
    env = tmp_path / "ahmad.env"
    env.write_text("YOUTUBE_CLIENT_ID=old\n")
    assert youtube._cmd_login(env, ask=answers(), ask_secret=answers()) == 1
    assert env.read_text() == "YOUTUBE_CLIENT_ID=old\n"


async def test_the_first_week_of_each_video_is_read(settings):
    s, seen = settings.model_copy(update=CONFIGURED), []
    answers = {"good": table([120, 61.5]), "unseen": table()}
    got = await youtube.results(s, [(v, UP) for v in answers], stop=bool, transport=plays(answers, seen))
    assert got == {"good": (120, 61.5), "unseen": (0, 0)}  # no rows: nobody watched it
    ask = seen[0]
    assert ask.url.host == "youtubeanalytics.googleapis.com" and ACCESS not in str(ask.url)
    assert ask.headers["Authorization"] == f"Bearer {ACCESS}"
    assert dict(ask.url.params) == {
        "ids": "channel==MINE",
        "startDate": "2026-12-01",
        "endDate": "2026-12-07",
        "metrics": "engagedViews,averageViewPercentage",
        "filters": "video==good",
    }


@pytest.mark.parametrize(
    "bad",
    [
        httpx.Response(500),
        httpx.Response(500, json={"kind": "youtubeAnalytics#resultTable"}),
        httpx.Response(200, json={"kind": "something else"}),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={}),
        table(["many", 5]),
        table([5]),
        table([-1, 5]),
        httpx.Response(200, text='{"kind": "youtubeAnalytics#resultTable", "rows": [[1e999, 5]]}'),
        httpx.Response(200, text='{"kind": "youtubeAnalytics#resultTable", "rows": [[0, 1e999]]}'),
        httpx.Response(200, text='{"kind": "youtubeAnalytics#resultTable", "rows": [[5, NaN]]}'),
        table([10**20, 5]),
    ],
)
async def test_an_answer_that_makes_no_sense_is_not_taken_for_a_zero(settings, bad):
    s = settings.model_copy(update=CONFIGURED)
    videos = [("bad", UP), ("good", UP)]
    got = await youtube.results(s, videos, stop=bool, transport=plays({"bad": bad, "good": table([7, 50])}))
    assert got == {"good": (7, 50)}


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(403, json={"error": {"message": f"no {ACCESS}"}}), youtube.NotAllowed),
        (httpx.Response(401), youtube.NotAllowed),
        (httpx.ConnectError(f"no {ACCESS}"), oauth.Unreadable),
    ],
)
async def test_numbers_that_cannot_be_read_are_a_fixed_reason(settings, answer, error):
    s = settings.model_copy(update=CONFIGURED)
    with pytest.raises(error) as e:
        await youtube.results(s, [("a", UP)], stop=bool, transport=plays({"a": answer}))
    assert ACCESS not in str(e.value) and type(e.value) is error


@pytest.mark.parametrize(
    ("at", "day"),
    [
        ("2026-12-02T07:59", "2026-12-01"),
        ("2026-12-02T08:00", "2026-12-02"),
        ("2026-07-02T06:59", "2026-07-01"),
        ("2026-07-02T07:00", "2026-07-02"),
        ("2026-03-08T07:30", "2026-03-07"),  # summer time starts later that day
        ("2026-03-09T07:30", "2026-03-09"),
        ("2026-11-01T07:30", "2026-11-01"),  # and ends later that day
        ("2026-11-02T07:30", "2026-11-01"),
        ("2027-03-14T07:30", "2027-03-13"),
        ("2027-03-15T07:30", "2027-03-15"),
        ("2027-11-07T07:30", "2027-11-07"),
        ("2027-11-08T07:30", "2027-11-07"),
        ("2026-01-01T07:30", "2025-12-31"),
    ],
)
def test_the_day_is_the_one_youtube_counts_in(at, day):
    assert youtube._pacific_day(datetime.fromisoformat(at + "+00:00")).isoformat() == day


@pytest.mark.parametrize("bad", [httpx.ReadTimeout("slow"), httpx.Response(403)])
async def test_one_failure_costs_one_video_and_a_second_ends_the_reading(settings, bad):
    s, seen = settings.model_copy(update=CONFIGURED), []
    answers = {"a": table([1, 50]), "b": bad, "c": table([3, 50]), "d": bad, "e": table([5, 50])}
    videos = [(v, UP) for v in answers]
    got = await youtube.results(s, videos, stop=bool, transport=plays(answers, seen))
    assert set(got) == {"a", "c"} and len(seen) == 4


@pytest.mark.parametrize("order", ["ab", "ba"])
async def test_the_failure_the_owner_can_fix_is_the_one_told(settings, order):
    s = settings.model_copy(update=CONFIGURED)
    answers = {"a": httpx.ReadTimeout("slow"), "b": httpx.Response(403)}
    with pytest.raises(youtube.NotAllowed):
        await youtube.results(s, [(v, UP) for v in order], stop=bool, transport=plays(answers))


async def test_a_stop_ends_the_reading(settings):
    s, seen = settings.model_copy(update=CONFIGURED), []
    answers = {v: table([1, 50]) for v in "abc"}
    videos = [(v, UP) for v in answers]
    got = await youtube.results(s, videos, stop=lambda: len(seen) == 1, transport=plays(answers, seen))
    assert set(got) == {"a"}


@pytest.mark.parametrize("ticked", ["upload", "readonly"])
def test_a_permission_left_unticked_saves_nothing(tmp_path, capsys, ticked):
    env = tmp_path / "ahmad.env"

    def google(request):  # what is ticked is only told in the first token answer
        scope = f"https://www.googleapis.com/auth/youtube.{ticked}"
        body = {"kind": "youtubeAnalytics#resultTable"}
        if request.url.host == "oauth2.googleapis.com":
            body = {"access_token": ACCESS, "refresh_token": REFRESH, "scope": scope}
        return httpx.Response(200, json=body)

    code = youtube._cmd_login(
        env,
        transport=httpx.MockTransport(google),
        ask=answers(CLIENT),
        ask_secret=answers(SECRET),
        open_url=browser(lambda q: [f"state={q['state'][0]}&code=the-code"], []),
        wait=5,
    )
    assert code == 1 and not env.exists() and "left unticked" in capsys.readouterr().out


@pytest.mark.parametrize("answer", [httpx.Response(403), httpx.Response(500)])
def test_a_sign_in_that_cannot_read_the_numbers_saves_nothing(tmp_path, capsys, answer):
    env = tmp_path / "ahmad.env"
    code = youtube._cmd_login(
        env,
        transport=exchange_transport([], answer=answer),
        ask=answers(CLIENT),
        ask_secret=answers(SECRET),
        open_url=browser(lambda q: [f"state={q['state'][0]}&code=the-code"], []),
        wait=5,
    )
    assert code == 1 and not env.exists()
    assert ("Analytics API" in capsys.readouterr().out.split("login failed")[1]) == (
        answer.status_code == 403
    )
