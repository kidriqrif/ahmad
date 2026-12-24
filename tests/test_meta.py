"""The Facebook and Instagram reel posts: what they send, what they refuse, when a failure means the video may
already be up (so core must not retry), and that no secret or server text reaches a message. Every request
goes to a fake transport that plays Meta's Graph and upload servers."""

import logging
import urllib.parse
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from ahmad.core import crosspost, importenv, meta, oauth, store
from ahmad.core.config import Settings
from tests.test_freebusy import answers

TOKEN = "page-token-SECRET-0123"  # noqa: S105  (a fake)
LONG = "long-token-SECRET"
MARKER = "MARKER-SECRET"
PAGE, IG, VIDEO, CONTAINER, MEDIA = "1111", "2222", "3333", "4444", "5555"
UPLOAD = f"https://rupload.facebook.com/video-upload/{meta.VERSION}/{VIDEO}"
IG_UPLOAD = f"https://rupload.facebook.com/ig-api-upload/{meta.VERSION}/{CONTAINER}"
REELS = f"{meta.GRAPH}/{PAGE}/video_reels"
CONFIGURED = {
    "meta_page_id": PAGE,
    "meta_page_token": SecretStr(TOKEN),
    "meta_instagram_id": IG,
}
FB_MAYBE = "Facebook may already have it, so check the page"
IG_MAYBE = "Instagram may already have it, so check the account"
OK = httpx.Response(200, json={"success": True})
READY = httpx.Response(200, json={"id": VIDEO, "status": {"video_status": "ready"}})
PROCESSING = httpx.Response(
    200, json={"status": {"video_status": "processing", "publishing_phase": {"publish_status": "draft"}}}
)
PUBLISHED = httpx.Response(
    200,
    json={
        "status": {
            "video_status": "ready",
            "publishing_phase": {"status": "completed", "publish_status": "published"},
        }
    },
)
FILE = b"0123456789"


@pytest.fixture(autouse=True)
def pauses(monkeypatch):
    """No test really waits: every pause is written down here instead of slept."""
    monkeypatch.setattr(meta, "BACKOFF", 0)
    delays = []

    async def record(seconds):
        delays.append(seconds)

    monkeypatch.setattr(meta.asyncio, "sleep", record)
    return delays


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "video.mp4"
    path.write_bytes(FILE)
    return path


def fake(*replies, seen=None):
    """Answers the requests in order, and keeps them in `seen`. A reply that is an exception is raised."""
    later = iter(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        reply = next(later)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return httpx.MockTransport(handler)


def form(request):
    return urllib.parse.parse_qs(request.content.decode())


def started(**extra):
    return httpx.Response(200, json={"video_id": VIDEO, **extra})


async def facebook(settings, video, *replies, seen=None):
    s = settings.model_copy(update=CONFIGURED)
    return await meta.post_facebook(
        s, None, video, "A <b>title</b>", "About", transport=fake(*replies, seen=seen)
    )


async def instagram(settings, video, *replies, seen=None):
    s = settings.model_copy(update=CONFIGURED)
    return await meta.post_instagram(s, None, video, "A title", "About", transport=fake(*replies, seen=seen))


def container(**extra):
    return httpx.Response(200, json={"id": CONTAINER, **extra})


def status(code):
    return httpx.Response(200, json={"status_code": code, "id": CONTAINER})


def test_each_post_is_configured_only_with_its_own_settings(settings):
    assert not meta.facebook_configured(settings) and not meta.instagram_configured(settings)
    s = settings.model_copy(update=CONFIGURED)
    assert meta.facebook_configured(s) and meta.instagram_configured(s)
    for gone in ("meta_page_id", "meta_page_token"):
        assert not meta.facebook_configured(s.model_copy(update={gone: None if "token" in gone else ""}))
    no_ig = s.model_copy(update={"meta_instagram_id": ""})
    assert meta.facebook_configured(no_ig) and not meta.instagram_configured(no_ig)
    assert not meta.instagram_configured(s.model_copy(update={"meta_page_token": None}))


def test_the_httpx_log_stays_quiet_because_some_addresses_hold_the_token():
    assert logging.getLogger("httpx").level == logging.WARNING


def test_the_graph_version_is_the_one_checked_against_the_changelog():
    assert meta.GRAPH.endswith("/v27.0") and meta.VERSION == "v27.0"


@pytest.mark.parametrize("given", [None, "https://rupload.facebook.com/video-upload/given"])
async def test_a_facebook_reel_takes_the_five_steps_in_order(settings, video, given):
    seen = []
    first = started(**({"upload_url": given} if given else {}))
    reply = await facebook(
        settings, video, first, OK, READY, httpx.Response(200, json={"success": True}), PUBLISHED, seen=seen
    )
    assert reply == VIDEO
    assert [(r.method, str(r.url).split("?")[0]) for r in seen] == [
        ("POST", REELS),
        ("POST", given or UPLOAD),
        ("GET", f"{meta.GRAPH}/{VIDEO}"),
        ("POST", REELS),
        ("GET", f"{meta.GRAPH}/{VIDEO}"),
    ]
    start, send, look, finish, after = seen
    assert form(start) == {"upload_phase": ["start"], "access_token": [TOKEN]}
    assert send.headers["authorization"] == f"OAuth {TOKEN}"
    assert send.headers["offset"] == "0" and send.headers["file_size"] == "10"
    assert send.headers["content-length"] == "10" and "transfer-encoding" not in send.headers
    assert send.content == FILE
    assert dict(look.url.params) == {"fields": "status", "access_token": TOKEN}
    assert form(finish) == {
        "upload_phase": ["finish"],
        "video_id": [VIDEO],
        "video_state": ["PUBLISHED"],
        "description": ["About"],
        "is_ai_generated": ["true"],
        "title": ["A btitle/b"],  # angle brackets are dropped
        "access_token": [TOKEN],
    }
    assert finish.extensions["timeout"]["read"] == 120.0  # the finish call gets longer than the others
    assert dict(after.url.params) == {"fields": "status", "access_token": TOKEN}


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.example/steal",
        "http://rupload.facebook.com/video-upload/x",  # not https
        "https://rupload.facebook.com.evil.example/x",
        "https://facebook.com/x",  # not a host below facebook.com
        12345,
    ],
)
async def test_the_token_never_goes_to_a_stranger(settings, video, bad):
    seen = []
    with pytest.raises(oauth.Unreadable) as e:
        await facebook(settings, video, started(upload_url=bad), seen=seen)
    assert "usable upload address" in str(e.value)
    assert [r.url.host for r in seen] == ["graph.facebook.com"]  # nothing went anywhere else
    seen.clear()
    with pytest.raises(oauth.Unreadable):
        await instagram(settings, video, container(uri=bad), seen=seen)
    assert [r.url.host for r in seen] == ["graph.facebook.com"]


async def test_an_instagram_reel_waits_until_the_video_is_ready(settings, video):
    seen = []
    reply = await instagram(
        settings,
        video,
        container(),
        OK,
        status("IN_PROGRESS"),
        status("FINISHED"),
        httpx.Response(200, json={"id": MEDIA}),
        seen=seen,
    )
    assert reply == MEDIA
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", f"/{meta.VERSION}/{IG}/media"),
        ("POST", f"/ig-api-upload/{meta.VERSION}/{CONTAINER}"),
        ("GET", f"/{meta.VERSION}/{CONTAINER}"),
        ("GET", f"/{meta.VERSION}/{CONTAINER}"),
        ("POST", f"/{meta.VERSION}/{IG}/media_publish"),
    ]
    made, send, poll, _, publish = seen
    assert form(made) == {
        "media_type": ["REELS"],
        "upload_type": ["resumable"],
        "caption": ["About"],
        "access_token": [TOKEN],
    }
    assert str(send.url) == IG_UPLOAD
    assert send.headers["authorization"] == f"OAuth {TOKEN}" and send.headers["file_size"] == "10"
    assert send.headers["content-length"] == "10" and "transfer-encoding" not in send.headers
    assert send.content == FILE
    assert dict(poll.url.params) == {"fields": "status_code", "access_token": TOKEN}
    assert form(publish) == {"creation_id": [CONTAINER], "access_token": [TOKEN]}
    assert publish.extensions["timeout"]["read"] == 120.0  # the publish call gets longer than the others


async def test_instagram_uses_the_upload_address_it_was_given(settings, video):
    seen = []
    where = "https://rupload.facebook.com/ig-api-upload/given"
    done = httpx.Response(200, json={"id": MEDIA})
    await instagram(settings, video, container(uri=where), OK, status("FINISHED"), done, seen=seen)
    assert str(seen[1].url) == where


def test_the_file_is_measured_not_read(video):
    assert meta._file(video) == 10


class Upload(httpx.AsyncBaseTransport):
    """Plays Instagram, and writes down the size of every piece of the upload body as it arrives."""

    def __init__(self):
        self.pieces = []

    async def handle_async_request(self, request):
        if request.url.host == "rupload.facebook.com":
            self.pieces.append([len(part) async for part in request.stream])
            return OK
        if request.method == "GET":
            return status("FINISHED")
        return httpx.Response(200, json={"id": MEDIA if request.url.path.endswith("publish") else CONTAINER})


async def test_the_file_goes_out_in_pieces_and_is_never_read_whole(settings, video, monkeypatch):
    def whole(_self):
        raise AssertionError("the whole file was read into memory")

    monkeypatch.setattr(Path, "read_bytes", whole)
    monkeypatch.setattr(meta, "CHUNK", 4)
    transport = Upload()
    s = settings.model_copy(update=CONFIGURED)
    assert await meta.post_instagram(s, None, video, "t", "d", transport=transport) == MEDIA
    assert transport.pieces == [[4, 4, 2]]


@pytest.mark.parametrize("code", ["ERROR", "EXPIRED"])
async def test_instagram_refusing_the_video_is_a_fixed_reason(settings, video, code):
    seen = []
    with pytest.raises(oauth.Unreadable) as e:
        await instagram(settings, video, container(), OK, status(code), seen=seen)
    assert str(e.value) == "Instagram refused the video"
    assert type(e.value) is oauth.Unreadable  # not published, so doing it again is safe
    assert seen[-1].method == "GET"  # it was never published


async def test_instagram_that_never_finishes_is_a_plain_failure(settings, video, monkeypatch):
    monkeypatch.setattr(meta, "POLL_TRIES", 3)
    with pytest.raises(oauth.Unreadable, match="took too long") as e:
        await instagram(settings, video, container(), OK, *[status("IN_PROGRESS")] * 3)
    assert type(e.value) is oauth.Unreadable  # nothing was published yet


async def test_both_platforms_look_every_20_seconds_and_stop_after_15_looks(settings, video, pauses):
    seen = []
    with pytest.raises(oauth.Unreadable, match="took too long"):
        await instagram(settings, video, container(), OK, *[status("IN_PROGRESS")] * 15, seen=seen)
    assert sum(r.method == "GET" for r in seen) == 15
    assert pauses == [20.0] * 15
    pauses.clear()
    seen.clear()
    with pytest.raises(crosspost.MaybePosted):
        await facebook(settings, video, started(), OK, READY, OK, *[PROCESSING] * 15, seen=seen)
    assert sum(r.method == "GET" for r in seen) == 1 + 15  # the look before the finish, then 15
    assert pauses == [20.0] * 15


async def test_a_status_that_says_error_stops_before_the_publish(settings, video):
    seen = []
    bad = httpx.Response(200, json={"status": {"video_status": "error"}})
    with pytest.raises(oauth.Unreadable, match="refused the video") as e:
        await facebook(settings, video, started(), OK, bad, seen=seen)
    assert len(seen) == 3 and type(e.value) is oauth.Unreadable


async def test_a_status_look_that_fails_does_not_stop_the_post(settings, video):
    seen = []
    # the look is tried three times, then given up; the finish still goes
    replies = [started(), OK, *[httpx.Response(500)] * 3, OK, PUBLISHED]
    assert await facebook(settings, video, *replies, seen=seen) == VIDEO
    assert len(seen) == 7


async def test_facebook_is_waited_for_until_it_says_published(settings, video, pauses):
    seen = []
    assert (
        await facebook(settings, video, started(), OK, READY, OK, PROCESSING, PUBLISHED, seen=seen) == VIDEO
    )
    assert len(seen) == 6 and pauses == [20.0]


@pytest.mark.parametrize(
    "state",
    [
        {"video_status": "upload_failed"},
        {"video_status": "expired"},
        {"video_status": "error"},
        {"video_status": "processing", "publishing_phase": {"publish_status": "error"}},
    ],
)
async def test_facebook_saying_it_did_not_publish_is_a_plain_failure_that_may_be_retried(
    settings, video, state
):
    bad = httpx.Response(200, json={"status": {**state, "message": MARKER}})
    with pytest.raises(oauth.Unreadable) as e:
        await facebook(settings, video, started(), OK, READY, OK, bad)
    assert str(e.value) == "Facebook rejected the video" and type(e.value) is oauth.Unreadable


@pytest.mark.parametrize(
    "polls",
    [
        [PROCESSING, PROCESSING],
        [httpx.Response(200, json={}), httpx.Response(200, json={})],
        [httpx.Response(200, json={"status": "published"}), httpx.Response(200, json={"status": None})],
        [httpx.Response(200, json={"status": {"publishing_phase": "published"}})] * 2,
        [httpx.Response(200, json={"status": {"video_status": "ready"}})]
        * 2,  # ready alone is not "published"
        [httpx.Response(200, text="not json")] * 2,
        [httpx.Response(403, json={"error": {"code": 100}})] * 2,
        [httpx.ConnectError("gone")] * 6,  # each look is tried three times
    ],
)
async def test_a_facebook_video_that_may_still_go_up_is_never_called_a_success(
    settings, video, monkeypatch, polls
):
    monkeypatch.setattr(meta, "POLL_TRIES", 2)
    with pytest.raises(crosspost.MaybePosted) as e:
        await facebook(settings, video, started(), OK, READY, OK, *polls)
    assert str(e.value) == FB_MAYBE


async def test_a_publish_that_says_it_failed_is_not_a_success(settings, video):
    with pytest.raises(crosspost.MaybePosted, match="may already have it"):
        await facebook(settings, video, started(), OK, READY, httpx.Response(200, json={"success": False}))


async def test_a_refusal_is_not_retried(settings, video):
    seen = []
    with pytest.raises(oauth.Unreadable) as e:
        await facebook(settings, video, started(), httpx.Response(400), seen=seen)
    assert "HTTP 400" in str(e.value) and len(seen) == 2


async def test_an_expired_token_says_to_log_in_again(settings, video):
    error = httpx.Response(400, json={"error": {"code": 190, "message": f"{MARKER} {TOKEN}"}})
    with pytest.raises(oauth.Unreadable, match="run the login again") as e:
        await facebook(settings, video, error)
    assert MARKER not in str(e.value) and TOKEN not in str(e.value)


@pytest.mark.parametrize(
    ("code", "said"),
    [
        (4, "Meta says too many requests, try later"),
        (17, "Meta says too many requests, try later"),
        (32, "Meta says too many requests, try later"),
        (613, "Meta says too many requests, try later"),
        (10, "Meta refused the permission, so log in again"),
        (200, "Meta refused the permission, so log in again"),
        (299, "Meta refused the permission, so log in again"),
        (190, "Facebook refused the access token; run the login again"),
        (100, "Facebook did not accept the request (HTTP 400)"),  # not in the list
        (300, "Facebook did not accept the request (HTTP 400)"),
        ("4", "Facebook did not accept the request (HTTP 400)"),  # only a whole number counts
        ([4], "Facebook did not accept the request (HTTP 400)"),
    ],
)
async def test_meta_error_codes_become_fixed_phrases_never_meta_text(settings, video, code, said):
    error = httpx.Response(400, json={"error": {"code": code, "message": f"{MARKER} {TOKEN}"}})
    with pytest.raises(oauth.Unreadable) as e:
        await facebook(settings, video, error)
    assert str(e.value) == said
    seen = []
    with pytest.raises(oauth.Unreadable) as e:
        await instagram(settings, video, error, seen=seen)
    assert str(e.value) == said.replace("Facebook", "Instagram") and len(seen) == 1


async def test_a_busy_upload_is_tried_again_and_then_given_up(settings, video):
    seen = []
    with pytest.raises(oauth.Unreadable) as e:
        await facebook(settings, video, started(), *[httpx.Response(503)] * 3, seen=seen)
    assert "HTTP 503" in str(e.value)
    assert [r.url.host for r in seen] == ["graph.facebook.com"] + ["rupload.facebook.com"] * 3
    seen.clear()
    reply = await facebook(
        settings,
        video,
        started(),
        httpx.Response(502),
        httpx.ConnectError("x"),
        OK,
        READY,
        OK,
        PUBLISHED,
        seen=seen,
    )
    assert reply == VIDEO and len(seen) == 7  # a dropped connection counts the same
    # every attempt sent the whole file again, from the start
    assert [r.content for r in seen if r.url.host == "rupload.facebook.com"] == [FILE] * 3


# What can go wrong with the finish (Facebook) or publish (Instagram) call after it was sent. Meta may have
# acted on it, so core must not run the whole post again: every one of these is MaybePosted.
UNSURE = [
    httpx.ReadTimeout("slow"),
    httpx.ConnectError("gone"),
    httpx.Response(500),
    httpx.Response(502, text="bad gateway"),
    httpx.Response(200, text="not json"),
    httpx.Response(200, json=[1, 2]),
    httpx.Response(404, text="no json error"),  # a 4xx that is not Meta's JSON error is not a clear refusal
    httpx.Response(400, json={"oops": 1}),
]


@pytest.mark.parametrize("bad", UNSURE)
async def test_a_finish_that_may_have_gone_through_is_maybe_posted(settings, video, bad):
    seen = []
    with pytest.raises(crosspost.MaybePosted) as e:
        await facebook(settings, video, started(), OK, READY, bad, seen=seen)
    assert str(e.value) == FB_MAYBE
    assert len(seen) == 4 and seen[-1].url.path.endswith("video_reels")  # one finish, and no look after it


@pytest.mark.parametrize(
    "bad",
    [
        *UNSURE,
        httpx.Response(200, json={}),  # no id in the answer
        httpx.Response(200, json={"id": "../x"}),
        httpx.Response(200, json={"id": 5}),
    ],
)
async def test_a_publish_that_may_have_gone_through_is_maybe_posted(settings, video, bad):
    seen = []
    with pytest.raises(crosspost.MaybePosted) as e:
        await instagram(settings, video, container(), OK, status("FINISHED"), bad, seen=seen)
    assert str(e.value) == IG_MAYBE
    assert sum(r.url.path.endswith("media_publish") for r in seen) == 1


@pytest.mark.parametrize("code", [400, 403, 429])
async def test_a_clear_refusal_of_the_finish_or_publish_is_a_plain_failure(settings, video, code):
    refusal = httpx.Response(code, json={"error": {"code": 100, "message": f"{MARKER} {TOKEN}"}})
    with pytest.raises(oauth.Unreadable) as e:
        await facebook(settings, video, started(), OK, READY, refusal)
    assert type(e.value) is oauth.Unreadable  # Meta said no, so a retry is safe
    assert str(e.value) == f"Facebook did not accept the request (HTTP {code})"
    with pytest.raises(oauth.Unreadable) as e:
        await instagram(settings, video, container(), OK, status("FINISHED"), refusal)
    assert type(e.value) is oauth.Unreadable
    assert str(e.value) == f"Instagram did not accept the request (HTTP {code})"


async def test_what_fails_before_the_finish_or_publish_is_a_plain_failure_that_may_be_retried(
    settings, video
):
    for replies in (
        [httpx.Response(500)],  # start
        [started(), httpx.Response(503), httpx.Response(503), httpx.Response(503)],  # upload
        [started(), OK, READY, httpx.Response(401, json={"error": {"code": 190}})],  # finish refused
    ):
        with pytest.raises(oauth.Unreadable) as e:
            await facebook(settings, video, *replies)
        assert type(e.value) is oauth.Unreadable
    for replies in (
        [httpx.ReadTimeout("x")],  # container
        [container(), httpx.Response(503), httpx.Response(503), httpx.Response(503)],  # upload
        [container(), OK, httpx.ReadTimeout("x"), httpx.ReadTimeout("x"), httpx.ReadTimeout("x")],  # poll
    ):
        with pytest.raises(oauth.Unreadable) as e:
            await instagram(settings, video, *replies)
        assert type(e.value) is oauth.Unreadable


async def test_the_steps_that_could_post_twice_are_never_repeated(settings, video):
    seen = []
    with pytest.raises(crosspost.MaybePosted):
        await facebook(settings, video, started(), OK, READY, httpx.Response(503), seen=seen)
    assert len(seen) == 4 and seen[-1].url.path.endswith("video_reels")  # one finish
    seen.clear()
    with pytest.raises(oauth.Unreadable):
        await facebook(settings, video, httpx.Response(503), seen=seen)
    assert len(seen) == 1  # one start
    seen.clear()
    with pytest.raises(crosspost.MaybePosted):
        await instagram(settings, video, container(), OK, status("FINISHED"), httpx.Response(500), seen=seen)
    assert sum(r.url.path.endswith("media_publish") for r in seen) == 1


@pytest.mark.parametrize(
    "replies",
    [
        [httpx.Response(403, json={"error": {"message": f"{MARKER} {TOKEN}"}})],
        [started(), httpx.Response(500, text=f"{MARKER} {TOKEN}")] + [httpx.Response(500, text=MARKER)] * 2,
        [started(), httpx.Response(200, json={"success": False, "message": MARKER})],
        [started(), OK, READY, httpx.Response(200, text=f"{MARKER} {TOKEN}")],
        [started(), OK, READY, httpx.Response(200, json={"success": False, "message": MARKER})],
        [started(), OK, httpx.Response(200, json={"status": {"video_status": "error", "x": MARKER}})],
        [
            started(),
            OK,
            READY,
            OK,
            httpx.Response(200, json={"status": {"video_status": "error", "x": MARKER}}),
        ],
        [httpx.ConnectError(f"{MARKER} {TOKEN} https://graph.facebook.com/{TOKEN}")],
        [httpx.Response(200, json={"video_id": f"{MARKER}/../x"})],
        [started(upload_url=f"https://evil.example/{MARKER}")],
    ],
)
async def test_no_message_holds_a_secret_or_server_text(settings, video, replies):
    with pytest.raises(oauth.Unreadable) as e:
        await facebook(settings, video, *replies)
    assert MARKER not in str(e.value) and TOKEN not in str(e.value) and "evil" not in str(e.value)
    with pytest.raises(oauth.Unreadable) as e:
        await instagram(settings, video, *replies)
    assert MARKER not in str(e.value) and TOKEN not in str(e.value) and "evil" not in str(e.value)


@pytest.mark.parametrize(
    "replies",
    [
        [httpx.Response(403, json={"error": {"code": 100, "message": f"{MARKER} {TOKEN}"}})],  # container
        [httpx.ConnectError(f"{MARKER} {TOKEN} https://graph.facebook.com/{TOKEN}")],
        [container(id=f"{MARKER}/../x")],
        [container(uri=f"https://evil.example/{MARKER}")],
        [container(), httpx.Response(500, text=f"{MARKER} {TOKEN}")] + [httpx.Response(500, text=MARKER)] * 2,
        [container(), OK, httpx.Response(200, json={"status_code": "ERROR", "status": MARKER})],
        [container(), OK, httpx.Response(200, json={"status_code": "EXPIRED", "error": MARKER})],
        [container(), OK, httpx.Response(200, text=f"{MARKER} {TOKEN}")],
        [container(), OK, httpx.Response(400, json={"error": {"code": 4, "message": f"{MARKER} {TOKEN}"}})],
        [container(), OK, status("FINISHED"), httpx.Response(200, json={"id": f"{MARKER}/../x"})],
        [container(), OK, status("FINISHED"), httpx.Response(500, text=f"{MARKER} {TOKEN}")],
        [container(), OK, status("FINISHED"), httpx.ReadTimeout(f"{MARKER} {TOKEN}")],
        [container(), OK, status("FINISHED"), httpx.Response(400, json={"error": {"message": MARKER}})],
        [container(), OK, status("FINISHED"), httpx.Response(200, json={"error": {"message": MARKER}})],
    ],
)
async def test_an_instagram_failure_never_holds_a_secret_or_server_text(settings, video, replies):
    with pytest.raises(oauth.Unreadable) as e:
        await instagram(settings, video, *replies)
    assert MARKER not in str(e.value) and TOKEN not in str(e.value) and "evil" not in str(e.value)
    assert "graph.facebook.com" not in str(e.value)


async def test_a_file_that_is_empty_or_too_big_is_refused_before_anything_is_sent(
    settings, tmp_path, video, monkeypatch
):
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    seen = []
    with pytest.raises(oauth.Unreadable, match="empty or too big"):
        await facebook(settings, empty, seen=seen)
    monkeypatch.setattr(meta, "MAX_BYTES", 5)
    with pytest.raises(oauth.Unreadable, match="empty or too big"):
        await instagram(settings, video, seen=seen)
    assert seen == []


def test_a_caption_is_plain_text_within_the_limit_and_keeps_the_ai_label():
    assert meta.caption("Hi <b>there</b>\n\nMade with AI") == "Hi bthere/b\n\nMade with AI"
    long = "x" * 3000 + "\n\nMade with AI"
    cut = meta.caption(long)
    assert len(cut) <= meta.LIMIT and cut.endswith("\n\nMade with AI")
    assert meta.caption("y" * 3000) == "y" * meta.LIMIT


ONE = {"data": [{"id": PAGE, "access_token": TOKEN}]}
OTHER = "other-page-token-SECRET"
TWO = {
    "data": [
        {"id": PAGE, "name": "First page", "access_token": TOKEN},
        {"id": "9", "name": "Second\x1b[31m page", "access_token": OTHER},
    ]
}


def meta_login(env, short="short-token-SECRET", *, accounts=None, instagram=None, seen=None, pick=()):
    """Plays the three Graph answers the login needs. `pick` is what the owner types for the page question."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        path = request.url.path.removeprefix(f"/{meta.VERSION}")
        if path == "/oauth/access_token":
            return httpx.Response(200, json={"access_token": LONG})
        if path == "/me/accounts":
            return httpx.Response(200, json=accounts or ONE)
        return httpx.Response(200, json=instagram or {"instagram_business_account": {"id": IG}, "id": PAGE})

    return meta._cmd_login(
        env,
        transport=httpx.MockTransport(handler),
        ask=answers("app-id-1", *pick),
        ask_secret=answers("app-secret-SECRET", short),
    )


def test_the_login_saves_three_meta_settings_and_prints_no_secret(tmp_path, capsys):
    env, seen = tmp_path / "ahmad.env", []
    assert meta_login(env, seen=seen) == 0
    assert env.read_text() == (  # the app secret is only used to sign in, never saved
        f"META_PAGE_ID={PAGE}\nMETA_PAGE_TOKEN={TOKEN}\nMETA_INSTAGRAM_ID={IG}\n"
    )
    out = capsys.readouterr().out
    assert "Facebook page and Instagram account found." in out and "saved 3 settings" in out
    assert all(x not in out for x in ("app-secret-SECRET", "short-token-SECRET", LONG, TOKEN))
    exchange, accounts, found = seen
    assert dict(exchange.url.params) == {
        "grant_type": "fb_exchange_token",
        "client_id": "app-id-1",
        "client_secret": "app-secret-SECRET",
        "fb_exchange_token": "short-token-SECRET",
    }
    assert accounts.url.params["access_token"] == LONG  # the long one, not the short one
    assert found.url.path.endswith(f"/{PAGE}") and found.url.params["fields"] == "instagram_business_account"


def test_with_several_pages_the_owner_types_the_id_of_the_one_to_use(tmp_path, capsys):
    env, seen = tmp_path / "ahmad.env", []
    assert meta_login(env, accounts=TWO, pick=("9",), seen=seen) == 0
    assert env.read_text() == (f"META_PAGE_ID=9\nMETA_PAGE_TOKEN={OTHER}\nMETA_INSTAGRAM_ID={IG}\n")
    out = capsys.readouterr().out
    assert f"{PAGE}  First page" in out and "9  Second[31m page" in out  # ids and names are listed
    assert "\x1b" not in out and all(x not in out for x in (TOKEN, OTHER, LONG))
    assert seen[2].url.path.endswith("/9") and seen[2].url.params["access_token"] == OTHER


@pytest.mark.parametrize("pick", ["77", ""])
def test_an_id_that_is_not_listed_saves_nothing(tmp_path, capsys, pick):
    env = tmp_path / "ahmad.env"
    assert meta_login(env, accounts=TWO, pick=(pick,)) == 1
    assert not env.exists()
    assert "not one of the listed pages" in capsys.readouterr().out


@pytest.mark.parametrize(
    "extra",
    [
        {"accounts": {"data": []}},
        {"accounts": {"data": "nope"}},
        {"accounts": {"data": [{"id": PAGE, "access_token": "a\nMETA_X=1"}]}},  # would add a line to the file
    ],
)
def test_a_login_that_finds_nothing_saves_nothing(tmp_path, capsys, extra):
    env = tmp_path / "ahmad.env"
    assert meta_login(env, **extra) == 1
    assert not env.exists()
    assert "SECRET" not in capsys.readouterr().out


def test_a_page_without_instagram_still_logs_in_for_facebook_alone(tmp_path, capsys):
    env = tmp_path / "ahmad.env"
    assert meta_login(env, instagram={"id": PAGE}) == 0  # the Page has no Instagram account linked
    assert env.read_text() == (
        f"META_PAGE_ID={PAGE}\nMETA_PAGE_TOKEN={TOKEN}\nMETA_INSTAGRAM_ID={meta.NO_INSTAGRAM}\n"
    )
    out = capsys.readouterr().out
    assert "Instagram stays off" in out and "saved 3 settings" in out
    assert all(x not in out for x in ("app-secret-SECRET", "short-token-SECRET", LONG, TOKEN))
    s = Settings(_env_file=env)  # read back the way core reads it
    assert meta.facebook_configured(s) and not meta.instagram_configured(s)


def test_a_facebook_only_login_replaces_an_older_instagram_id_when_imported(tmp_path):
    staging, core = tmp_path / "staging.env", tmp_path / "core" / "ahmad.env"
    core.parent.mkdir()
    core.write_text("META_PAGE_ID=old-page\nMETA_PAGE_TOKEN=old-token\nMETA_INSTAGRAM_ID=old-ig\n")
    assert meta_login(staging, instagram={"id": PAGE}) == 0  # the new Page has no Instagram account
    importenv.merge(core, importenv.parse(staging.read_bytes(), "staging file"))
    s = Settings(_env_file=core, crosspost_to="facebook,instagram")
    assert s.meta_page_id == PAGE and not meta.instagram_configured(s) and meta.facebook_configured(s)
    assert crosspost.enabled(s) == ["facebook"]


def test_meta_settings_already_there_are_never_replaced(tmp_path):
    env = tmp_path / "ahmad.env"
    env.write_text("META_PAGE_ID=old\n")
    assert meta._cmd_login(env, ask=answers(), ask_secret=answers()) == 1
    assert env.read_text() == "META_PAGE_ID=old\n"


@pytest.mark.parametrize("stop", [True, False])
@pytest.mark.parametrize("post", [meta.post_instagram, meta.post_facebook])
async def test_a_video_goes_public_unless_stop_was_said_while_it_was_sent(settings, conn, video, post, stop):
    seen = []

    def handler(request):
        if request.method == "POST" and "rupload" not in request.url.host:
            seen.append(request.content)
        if request.method == "GET":
            store.set_state(conn, "halt", "1" if stop else "0")
            done = {"publishing_phase": {"publish_status": "published"}}  # Facebook's words, then Instagram's
            return httpx.Response(200, json={"status": done, "status_code": "FINISHED"})
        return httpx.Response(200, json={"id": "1", "video_id": "1", "success": True})

    s, web = settings.model_copy(update=CONFIGURED), httpx.MockTransport(handler)
    if stop:
        with pytest.raises(oauth.Unreadable, match="stopped") as e:
            await post(s, conn, video, "t", "d", transport=web)
        assert type(e.value) is oauth.Unreadable
    else:
        assert await post(s, conn, video, "t", "d", transport=web) == "1"
    assert any(b"creation_id" in x or b"finish" in x for x in seen) is not stop
