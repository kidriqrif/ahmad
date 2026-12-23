"""The TikTok post: what it sends and in which order, what it refuses, where the rotated refresh token goes,
and that no secret or server text reaches a message. Every request goes to a fake transport that plays
TikTok's token, account, upload-start, upload and status endpoints."""

import hashlib
import http.server
import json
import re
import socket
import urllib.parse

import httpx
import pytest
from pydantic import SecretStr

from ahmad.core import crosspost, oauth, store, tiktok
from tests.test_freebusy import answers, browser

MIB = 1024 * 1024
KEY = "client-key-1"
SECRET = "client-secret-SECRET-0123"  # noqa: S105  (a fake)
REFRESH = "refresh-token-SECRET-0123"
ACCESS = "access-token-SECRET-0123"
MARKER = "MARKER-SECRET"
UPLOAD = "https://open-upload.tiktokapis.com/video/?upload_id=u1"
CONFIGURED = {
    "tiktok_client_key": KEY,
    "tiktok_client_secret": SecretStr(SECRET),
    "tiktok_refresh_token": SecretStr(REFRESH),
}
OK = {"code": "ok", "message": "", "log_id": "1"}
STAGES = {
    "/v2/oauth/token/": "token",
    "/v2/post/publish/creator_info/query/": "creator",
    "/v2/post/publish/video/init/": "init",
    "/v2/post/publish/status/fetch/": "status",
}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(tiktok, "BACKOFF", 0)
    monkeypatch.setattr(tiktok, "POLL_EVERY", 0)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "video.mp4"
    path.write_bytes(b"0123456789")
    return path


class Tiktok:
    """Plays TikTok. `puts` answers the first chunk uploads in order (an error in the list is raised; after
    the list a chunk gets 206, the last one 201); `refuse` makes a stage answer with the same response (or
    raise the same error) every time; `statuses` are the polls. Every token call answers with a refresh
    token of its own (rotated-1, -2)."""

    def __init__(
        self,
        conn=None,
        *,
        privacy=("SELF_ONLY", "PUBLIC_TO_EVERYONE"),
        upload=UPLOAD,
        puts=(),
        refuse=None,
        statuses=("PROCESSING_UPLOAD", "PUBLISH_COMPLETE"),
        creator=None,
    ):
        self.conn, self.upload, self.refuse = conn, upload, refuse or {}
        self.puts, self.statuses = list(puts), iter(statuses)
        self.creator = {"privacy_level_options": list(privacy), **(creator or {})}
        self.seen: list[httpx.Request] = []
        self.refreshed: list[str] = []  # the refresh token each refresh presented
        self.state_at_creator: list[str] = []  # what core's database held when each account check arrived
        self.state_at_init: list[str] = []  # what core's database held when each init request arrived
        self.inits = 0
        self.transport = httpx.MockTransport(self)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        stage = "put" if request.method == "PUT" else STAGES[request.url.path]
        if stage in self.refuse:
            answer = self.refuse[stage]
            if isinstance(answer, Exception):
                raise answer
            return answer
        if stage == "token":
            form = urllib.parse.parse_qs(request.content.decode())
            self.refreshed.append(form["refresh_token"][0])
            return httpx.Response(
                200, json={"access_token": ACCESS, "refresh_token": f"rotated-{len(self.refreshed)}-SECRET"}
            )
        if stage == "creator":
            if self.conn is not None:
                self.state_at_creator.append(store.get_state(self.conn, tiktok.STATE_REFRESH))
            return httpx.Response(200, json={"data": self.creator, "error": OK})
        if stage == "init":
            self.inits += 1
            if self.conn is not None:
                self.state_at_init.append(store.get_state(self.conn, tiktok.STATE_REFRESH))
            data = {"publish_id": f"pub-{self.inits}", "upload_url": self.upload}
            return httpx.Response(200, json={"data": data, "error": OK})
        if stage == "status":
            return httpx.Response(200, json={"data": {"status": next(self.statuses)}, "error": OK})
        if self.puts:
            answer = self.puts.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        last = int(re.fullmatch(r"bytes \d+-(\d+)/(\d+)", request.headers["content-range"]).group(1))
        total = int(request.headers["content-range"].rsplit("/", 1)[1])
        return httpx.Response(201 if last == total - 1 else 206)

    def of(self, stage):
        return [r for r in self.seen if (STAGES.get(r.url.path) or "put") == stage]

    def order(self):
        return [STAGES.get(r.url.path) or "put" for r in self.seen]


def refused(stage_body=None, status=400):
    return httpx.Response(
        status, json=stage_body or {"error": {"code": "bad", "message": f"{MARKER} {ACCESS}"}}
    )


def test_it_is_configured_only_with_all_three_settings(settings):
    assert not tiktok.configured(settings)
    s = settings.model_copy(update=CONFIGURED)
    assert tiktok.configured(s)
    for field in ("tiktok_client_key", "tiktok_client_secret", "tiktok_refresh_token"):
        assert not tiktok.configured(
            s.model_copy(update={field: "" if field == "tiktok_client_key" else None})
        )


async def test_a_post_goes_through_the_steps_in_order_and_says_it_is_made_by_ai(settings, conn, video):
    fake = Tiktok(conn)
    s = settings.model_copy(update=CONFIGURED)
    publish_id = await tiktok.post(s, conn, video, "A <b>title</b>", "About", transport=fake.transport)
    assert publish_id == "pub-1"
    assert fake.order() == ["token", "creator", "init", "put", "status", "status"]
    token_request = fake.of("token")[0]
    assert token_request.content.decode() == urllib.parse.urlencode(
        {"client_key": KEY, "client_secret": SECRET, "grant_type": "refresh_token", "refresh_token": REFRESH}
    )
    creator = fake.of("creator")[0]
    assert creator.headers["authorization"] == f"Bearer {ACCESS}" and creator.content == b""
    init = fake.of("init")[0]
    assert init.headers["authorization"] == f"Bearer {ACCESS}"
    assert json.loads(init.content) == {
        "post_info": {
            "title": "A btitle/b\n\nAbout",  # angle brackets are dropped
            "privacy_level": "SELF_ONLY",
            "disable_comment": False,
            "disable_duet": False,
            "disable_stitch": False,
            "brand_content_toggle": False,
            "brand_organic_toggle": False,
            "is_aigc": True,
        },
        "source_info": {"source": "FILE_UPLOAD", "video_size": 10, "chunk_size": 10, "total_chunk_count": 1},
    }
    put = fake.of("put")[0]
    assert str(put.url) == UPLOAD and put.content == b"0123456789"
    assert put.headers["content-type"] == "video/mp4" and put.headers["content-length"] == "10"
    assert put.headers["content-range"] == "bytes 0-9/10"
    assert [json.loads(r.content) for r in fake.of("status")] == [{"publish_id": "pub-1"}] * 2
    assert all(r.headers["authorization"] == f"Bearer {ACCESS}" for r in fake.of("status"))
    # the API calls say what they send; the token call is a form
    assert all(r.headers["content-type"] == tiktok.JSON for r in fake.of("creator") + fake.of("init"))
    assert all(r.headers["content-type"] == tiktok.JSON for r in fake.of("status"))
    assert token_request.headers["content-type"] == "application/x-www-form-urlencoded"


async def test_the_token_goes_only_to_the_api_host(settings, conn, video):
    elsewhere = "https://v16-upload.tiktokcdn.com/video/?upload_id=u2"  # the host is whatever TikTok returned
    fake = Tiktok(conn, upload=elsewhere)
    await tiktok.post(settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport)
    sent_with_token = {r.url.host for r in fake.seen if "authorization" in r.headers}
    assert sent_with_token == {"open.tiktokapis.com"}
    [put] = fake.of("put")
    assert put.url.host == "v16-upload.tiktokcdn.com" and str(put.url) == elsewhere
    assert put.headers["content-range"] == "bytes 0-9/10" and put.headers["content-length"] == "10"
    assert "authorization" not in put.headers
    assert ACCESS.encode() not in put.content and REFRESH.encode() not in put.content


@pytest.mark.parametrize(
    ("size", "ranges"),
    [
        (3, ["0-2"]),  # smaller than a chunk: sent whole
        (4, ["0-3"]),
        (10, ["0-3", "4-9"]),  # the last chunk takes what is left over
        (13, ["0-3", "4-7", "8-12"]),
    ],
)
async def test_a_big_file_goes_in_chunks_with_the_right_ranges(
    settings, conn, tmp_path, monkeypatch, size, ranges
):
    monkeypatch.setattr(tiktok, "MAX_CHUNK", 4)
    path = tmp_path / "big.mp4"
    path.write_bytes(bytes(range(size)))
    fake = Tiktok(conn)
    await tiktok.post(settings.model_copy(update=CONFIGURED), conn, path, "t", "d", transport=fake.transport)
    source = json.loads(fake.of("init")[0].content)["source_info"]
    assert source == {
        "source": "FILE_UPLOAD",
        "video_size": size,
        "chunk_size": min(size, 4),
        "total_chunk_count": len(ranges),
    }
    puts = fake.of("put")
    assert [r.headers["content-range"] for r in puts] == [f"bytes {x}/{size}" for x in ranges]
    assert b"".join(r.content for r in puts) == bytes(range(size))
    assert all(r.headers["content-length"] == str(len(r.content)) for r in puts)


@pytest.mark.parametrize(
    ("size", "chunk_size"),
    [
        (5 * MIB, 5 * MIB),  # one chunk
        (64 * MIB, 64 * MIB),  # exactly the biggest chunk is still one
        (65 * MIB, 65 * MIB // 2),  # over 64 MB must be at least two
        (65 * MIB + 1, (65 * MIB + 1) // 2),  # the last chunk takes the odd byte
        (100 * MIB, 50 * MIB),  # the old code said one 64 MB chunk, which TikTok refuses
        (128 * MIB, 64 * MIB),
        (192 * MIB, 64 * MIB),
    ],
)
async def test_every_size_is_cut_the_way_tiktok_requires(tmp_path, size, chunk_size):
    path = tmp_path / "v.mp4"
    with path.open("wb") as f:
        f.truncate(size)
    chunk, total = tiktok._chunks(size)
    assert chunk == chunk_size and total == size // chunk  # the count rounds down
    assert total >= 2 or size <= 64 * MIB
    sent = []

    def handler(request):
        first, last, whole = map(
            int, re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", request.headers["content-range"]).groups()
        )
        assert whole == size and int(request.headers["content-length"]) == last - first + 1 == len(
            request.content
        )
        sent.append((first, last))
        return httpx.Response(201 if last == size - 1 else 206)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await tiktok._send(client, UPLOAD, path, size, chunk, total)
    assert len(sent) == total
    assert sent[0][0] == 0 and sent[-1][1] == size - 1  # the whole file, exactly
    assert all(b[0] == a[1] + 1 for a, b in zip(sent, sent[1:], strict=False))  # no gap, no overlap
    lengths = [last - first + 1 for first, last in sent]
    assert all(5 * MIB <= n <= 64 * MIB for n in lengths[:-1])
    assert lengths[-1] <= 128 * MIB and (size < 5 * MIB or lengths[-1] >= 5 * MIB)


async def test_the_new_refresh_token_is_saved_before_the_next_call(settings, conn, video):
    fake = Tiktok(conn)
    await tiktok.post(settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport)
    # already there when the very next request (the account check) went out, and still there for the init
    assert fake.state_at_creator == ["rotated-1-SECRET"] and fake.state_at_init == ["rotated-1-SECRET"]
    assert store.get_state(conn, tiktok.STATE_REFRESH) == "rotated-1-SECRET"
    assert store.get_state(conn, tiktok.STATE_BASE) == hashlib.sha256(REFRESH.encode()).hexdigest()


async def test_each_post_uses_the_token_the_one_before_it_was_given(settings, conn, video):
    fake = Tiktok(conn, statuses=["PUBLISH_COMPLETE"] * 2)  # one fake, so every refresh answers differently
    s = settings.model_copy(update=CONFIGURED)
    await tiktok.post(s, conn, video, "t", "d", transport=fake.transport)
    await tiktok.post(s, conn, video, "t", "d", transport=fake.transport)
    assert fake.refreshed == [REFRESH, "rotated-1-SECRET"]  # the second one is not the settings value
    assert store.get_state(conn, tiktok.STATE_REFRESH) == "rotated-2-SECRET"


async def test_the_new_token_stays_saved_when_a_later_step_fails(settings, conn, video):
    fake = Tiktok(conn, refuse={"init": refused()})
    with pytest.raises(oauth.Unreadable):
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert store.get_state(conn, tiktok.STATE_REFRESH) == "rotated-1-SECRET"


async def test_a_token_answer_without_an_access_token_still_keeps_the_new_refresh_token(
    settings, conn, video
):
    fake = Tiktok(conn, refuse={"token": httpx.Response(200, json={"refresh_token": "only-new-SECRET"})})
    with pytest.raises(oauth.Unreadable) as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert str(e.value) == "TikTok did not answer" and type(e.value) is oauth.Unreadable
    assert store.get_state(conn, tiktok.STATE_REFRESH) == "only-new-SECRET"  # the old one may be dead now
    assert fake.order() == ["token"]


async def test_the_token_and_its_fingerprint_are_saved_together_or_not_at_all(settings, conn, video):
    store.set_state(conn, tiktok.STATE_REFRESH, "old-stored-SECRET")
    store.set_state(conn, tiktok.STATE_BASE, hashlib.sha256(REFRESH.encode()).hexdigest())
    # the second key cannot be written, whichever way SQLite writes it
    conn.execute(
        "CREATE TRIGGER stop_insert BEFORE INSERT ON state WHEN NEW.key = 'tiktok.refresh.base' "
        "BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    conn.execute(
        "CREATE TRIGGER stop_update BEFORE UPDATE ON state WHEN NEW.key = 'tiktok.refresh.base' "
        "BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    fake = Tiktok(conn)
    with pytest.raises(oauth.Unreadable) as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert str(e.value) == "TikTok sign-in could not be saved, so log in again"
    assert type(e.value) is oauth.Unreadable  # a plain one: nothing was posted
    assert fake.refreshed == ["old-stored-SECRET"] and fake.order() == ["token"]  # nothing went out after it
    assert store.get_state(conn, tiktok.STATE_REFRESH) == "old-stored-SECRET"  # the first write was undone
    assert not conn.in_transaction


async def test_a_new_login_beats_a_token_saved_for_the_old_one(settings, conn, video):
    s = settings.model_copy(update=CONFIGURED)
    await tiktok.post(s, conn, video, "t", "d", transport=Tiktok(conn).transport)
    fresh = s.model_copy(update={"tiktok_refresh_token": SecretStr("fresh-login-SECRET")})
    fake = Tiktok(conn)
    await tiktok.post(fresh, conn, video, "t", "d", transport=fake.transport)
    assert fake.refreshed == ["fresh-login-SECRET"]


@pytest.mark.parametrize(
    "where",
    [
        "https://evil.example/steal",
        "http://open-upload.tiktokapis.com/video/",  # not https
        "https://203.0.113.5/video/",  # a bare number
        "https://tiktokapis.com.evil.example/video/",
        "https://evil.example@open-upload.tiktokapis.com/video/",  # a sign-in part
        "",
    ],
)
async def test_the_upload_address_must_be_tiktoks(settings, conn, video, where):
    fake = Tiktok(conn, upload=where)
    with pytest.raises(oauth.Unreadable, match="usable upload address"):
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert fake.order() == ["token", "creator", "init"]  # nothing was sent to the address


async def test_an_account_that_cannot_post_privately_is_a_fixed_reason(settings, conn, video):
    fake = Tiktok(conn, privacy=("PUBLIC_TO_EVERYONE",))
    with pytest.raises(oauth.Unreadable, match="will not take a private post from this account"):
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert "init" not in fake.order()


async def test_what_the_account_switched_off_stays_off(settings, conn, video):
    fake = Tiktok(conn, creator={"comment_disabled": True, "duet_disabled": False, "stitch_disabled": True})
    await tiktok.post(settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport)
    post_info = json.loads(fake.of("init")[0].content)["post_info"]
    assert (post_info["disable_comment"], post_info["disable_duet"], post_info["disable_stitch"]) == (
        True,
        False,
        True,
    )


def test_the_caption_is_plain_and_cut():
    assert tiktok.caption("<b>Hi</b>", "") == "bHi/b"
    assert len(tiktok.caption("x" * 3000, "y")) == tiktok.CAPTION_MAX
    assert "<" not in tiktok.caption("a<script>", "b>")


async def test_a_refusal_is_not_retried_but_a_server_error_is_retried_then_fails(settings, conn, video):
    s = settings.model_copy(update=CONFIGURED)
    fake = Tiktok(conn, refuse={"init": refused()})
    with pytest.raises(oauth.Unreadable) as e:
        await tiktok.post(s, conn, video, "t", "d", transport=fake.transport)
    assert "HTTP 400" in str(e.value) and fake.order().count("init") == 1
    fake = Tiktok(conn, refuse={"init": httpx.Response(503, text=MARKER)})
    with pytest.raises(oauth.Unreadable, match="did not answer"):
        await tiktok.post(s, conn, video, "t", "d", transport=fake.transport)
    assert fake.order().count("init") == tiktok.TRIES


async def test_a_chunk_that_fails_is_sent_again_but_a_refused_one_is_not(settings, conn, video):
    s = settings.model_copy(update=CONFIGURED)
    fake = Tiktok(conn, puts=[httpx.Response(503), httpx.Response(502), httpx.Response(201)])
    assert await tiktok.post(s, conn, video, "t", "d", transport=fake.transport) == "pub-1"
    assert len(fake.of("put")) == 3
    fake = Tiktok(conn, puts=[httpx.Response(416, text=MARKER)])
    with pytest.raises(oauth.Unreadable, match="HTTP 416"):
        await tiktok.post(s, conn, video, "t", "d", transport=fake.transport)
    assert len(fake.of("put")) == 1
    fake = Tiktok(conn, puts=[httpx.Response(503)] * 3)
    with pytest.raises(
        crosspost.MaybePosted
    ):  # the only chunk is the last: an earlier try may have been taken
        await tiktok.post(s, conn, video, "t", "d", transport=fake.transport)
    assert len(fake.of("put")) == tiktok.TRIES


async def test_an_expired_upload_address_starts_over_once(settings, conn, video):
    s = settings.model_copy(update=CONFIGURED)
    fake = Tiktok(conn, puts=[httpx.Response(403)])
    assert (
        await tiktok.post(s, conn, video, "t", "d", transport=fake.transport) == "pub-2"
    )  # the second start
    assert fake.order().count("init") == 2
    assert [json.loads(r.content)["publish_id"] for r in fake.of("status")] == ["pub-2", "pub-2"]
    fake = Tiktok(conn, puts=[httpx.Response(403), httpx.Response(403)])
    with pytest.raises(oauth.Unreadable, match="expired twice"):
        await tiktok.post(s, conn, video, "t", "d", transport=fake.transport)
    assert fake.order().count("init") == 2


async def test_a_failed_status_is_a_plain_error_that_core_may_try_again(settings, conn, video):
    fake = Tiktok(conn, statuses=["FAILED"])  # TikTok says it did not post, so another go is safe
    with pytest.raises(oauth.Unreadable, match="TikTok refused the video") as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert type(e.value) is oauth.Unreadable


def sent_once(fake):
    """The video went up once and was not started over: a retry would have posted it a second time."""
    return fake.order().count("init") == 1 and len(fake.of("put")) == 1


async def test_a_status_that_never_finishes_is_maybe_posted(settings, conn, video, monkeypatch):
    monkeypatch.setattr(tiktok, "POLL_FOR", 0)  # out of time at the first answer, so nothing sleeps
    forever = Tiktok(conn, statuses=iter(lambda: "PROCESSING_UPLOAD", None))
    with pytest.raises(crosspost.MaybePosted) as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=forever.transport
        )
    assert str(e.value) == tiktok.MAYBE == "TikTok may already have it, so check the account"
    assert sent_once(forever) and forever.order().count("status") == 1


@pytest.mark.parametrize(
    "trouble",
    [
        pytest.param(httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}}), id="429"),
        pytest.param(httpx.Response(503, text=MARKER), id="5xx"),
        pytest.param(httpx.Response(401, json={"error": {"code": "access_token_invalid"}}), id="refused"),
        pytest.param(httpx.ConnectError(f"{MARKER} {UPLOAD}"), id="network"),
    ],
)
async def test_trouble_with_the_status_after_the_last_chunk_is_maybe_posted(settings, conn, video, trouble):
    fake = Tiktok(conn, refuse={"status": trouble})
    with pytest.raises(crosspost.MaybePosted) as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert str(e.value) == tiktok.MAYBE and MARKER not in str(e.value)
    assert sent_once(fake)  # the status was asked about, but the video was not sent or started again
    assert fake.order().count("status") >= 1


async def test_a_resent_last_chunk_that_gets_416_is_maybe_posted(settings, conn, video):
    # the first try's answer was lost, so TikTok may have taken it; the second try no longer fits its progress
    fake = Tiktok(conn, puts=[httpx.Response(503), httpx.Response(416, text=MARKER)])
    with pytest.raises(crosspost.MaybePosted) as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert str(e.value) == tiktok.MAYBE
    assert len(fake.of("put")) == 2 and fake.order().count("init") == 1 and "status" not in fake.order()


@pytest.mark.parametrize("refusal", [403, 400])
@pytest.mark.parametrize(
    "before",
    [
        pytest.param([httpx.Response(503)], id="5xx"),
        pytest.param([httpx.ConnectError(MARKER)], id="network"),
        pytest.param([httpx.ReadTimeout(MARKER), httpx.Response(502)], id="timeout-then-5xx"),
    ],
)
async def test_a_refusal_of_a_resent_last_chunk_is_maybe_posted_and_never_starts_over(
    settings, conn, video, before, refusal
):
    # an earlier try of the last chunk got no clear answer, so TikTok may have taken it and may post the video
    fake = Tiktok(conn, puts=[*before, httpx.Response(refusal, text=MARKER)])
    with pytest.raises(crosspost.MaybePosted) as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert str(e.value) == tiktok.MAYBE and MARKER not in str(e.value)
    assert len(fake.of("put")) == len(before) + 1 and fake.order().count("init") == 1
    assert "status" not in fake.order()


@pytest.mark.parametrize(
    "puts",
    [
        pytest.param([httpx.Response(206), httpx.Response(403)], id="last-chunk-first-try"),
        pytest.param([httpx.Response(503), httpx.Response(403)], id="resent-chunk-that-is-not-the-last"),
    ],
)
async def test_a_403_that_cannot_hide_a_finished_upload_still_starts_over(
    settings, conn, tmp_path, monkeypatch, puts
):
    monkeypatch.setattr(tiktok, "MAX_CHUNK", 4)
    path = tmp_path / "two.mp4"
    path.write_bytes(bytes(10))  # two chunks: 0-3 and 4-9
    fake = Tiktok(conn, puts=puts)
    assert (
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, path, "t", "d", transport=fake.transport
        )
        == "pub-2"
    )
    assert fake.order().count("init") == 2


@pytest.mark.parametrize("code", [200, 202, 206])
async def test_an_answer_to_the_last_chunk_that_tiktok_does_not_document_is_maybe_posted(
    settings, conn, video, code
):
    fake = Tiktok(conn, puts=[httpx.Response(code, text=MARKER)])
    with pytest.raises(crosspost.MaybePosted) as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert str(e.value) == tiktok.MAYBE and sent_once(fake) and "status" not in fake.order()


async def test_trouble_before_the_last_chunk_is_taken_stays_a_plain_error(
    settings, conn, tmp_path, monkeypatch
):
    monkeypatch.setattr(tiktok, "MAX_CHUNK", 4)
    path = tmp_path / "two.mp4"
    path.write_bytes(bytes(10))  # two chunks: 0-3 and 4-9
    s = settings.model_copy(update=CONFIGURED)
    for puts in (
        [httpx.Response(503)] * 3,
        [httpx.Response(503), httpx.Response(416)],
        [httpx.Response(400)],
    ):
        fake = Tiktok(conn, puts=puts)
        with pytest.raises(oauth.Unreadable) as e:
            await tiktok.post(s, conn, path, "t", "d", transport=fake.transport)
        assert type(e.value) is oauth.Unreadable and "status" not in fake.order()
    fake = Tiktok(
        conn, puts=[httpx.Response(206), httpx.Response(503), httpx.Response(503), httpx.Response(503)]
    )
    with pytest.raises(crosspost.MaybePosted):  # the first chunk is in; the last one may have been taken
        await tiktok.post(s, conn, path, "t", "d", transport=fake.transport)
    assert "status" not in fake.order()


async def test_the_daily_post_limit_has_fixed_words(settings, conn, video):
    body = {"data": {}, "error": {"code": "spam_risk_too_many_posts", "message": MARKER}}
    fake = Tiktok(conn, refuse={"creator": httpx.Response(200, json=body)})
    with pytest.raises(oauth.Unreadable, match="limit on posts is reached for today") as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert MARKER not in str(e.value) and "init" not in fake.order()


async def test_the_known_account_problem_gets_words_a_reader_can_act_on(settings, conn, video):
    body = {"error": {"code": "unaudited_client_can_only_post_to_private_accounts", "message": MARKER}}
    fake = Tiktok(conn, refuse={"init": httpx.Response(403, json=body)})
    with pytest.raises(oauth.Unreadable, match="private account") as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert MARKER not in str(e.value)


@pytest.mark.parametrize("stage", ["token", "creator", "init", "status", "put"])
@pytest.mark.parametrize(
    "response",
    [
        refused(),
        refused(status=500),
        httpx.Response(200, text=f"{MARKER} {REFRESH} {ACCESS}"),  # not JSON
        httpx.Response(200, json={"error": {"code": MARKER, "message": REFRESH}, "data": {"status": MARKER}}),
        httpx.Response(401, json={"error": MARKER, "error_description": f"{REFRESH} {SECRET}"}),
    ],
)
async def test_no_failure_message_holds_a_token_or_server_text(settings, conn, video, stage, response):
    fake = Tiktok(conn, refuse={stage: response})
    with pytest.raises(oauth.Unreadable) as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    shown = str(e.value)
    secrets_ = (MARKER, REFRESH, ACCESS, SECRET, KEY, "rotated-1", "pub-1", "tiktokapis", "open-upload")
    assert all(x not in shown for x in secrets_)
    if stage in ("token", "creator", "init"):  # nothing was uploaded yet, so core may start over
        assert type(e.value) is oauth.Unreadable
    if stage == "status":  # the video is up, so core must not start over
        assert isinstance(e.value, crosspost.MaybePosted)


async def test_an_unreachable_server_is_a_fixed_reason(settings, conn, video):
    def down(request):
        raise httpx.ConnectError(f"{MARKER} {request.url}")

    with pytest.raises(oauth.Unreadable) as e:
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=httpx.MockTransport(down)
        )
    assert str(e.value) == "TikTok could not be reached"


async def test_an_empty_or_too_big_file_is_refused_before_anything_is_sent(
    settings, conn, tmp_path, monkeypatch
):
    s = settings.model_copy(update=CONFIGURED)
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    big = tmp_path / "big.mp4"
    big.write_bytes(b"x" * 10)
    monkeypatch.setattr(tiktok, "MAX_BYTES", 5)
    for path in (empty, big):
        fake = Tiktok(conn)
        with pytest.raises(oauth.Unreadable, match="empty or too big"):
            await tiktok.post(s, conn, path, "t", "d", transport=fake.transport)
        assert fake.seen == []


def login_transport(seen, *, refresh=REFRESH):
    def handler(request):
        seen.append(request)
        form = urllib.parse.parse_qs(request.content.decode())
        assert form["grant_type"] == ["authorization_code"]
        body = {"access_token": ACCESS, "open_id": "someone"}
        if refresh:
            body["refresh_token"] = refresh
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


def login(tmp_path, callback_query, hits, transport, **kwargs):
    env = tmp_path / "ahmad.env"
    code = tiktok._cmd_login(
        env,
        transport=transport,
        ask=answers(KEY),
        ask_secret=answers(SECRET),
        open_url=browser(callback_query, hits),
        wait=5,
        **kwargs,
    )
    return code, env


def test_the_sign_in_saves_three_tiktok_settings_and_prints_no_secret(tmp_path, capsys):
    seen, hits = [], []
    code, env = login(
        tmp_path,
        lambda q: ["state=wrong&code=evil", f"state={q['state'][0]}&code=the-code"],  # the first is ignored
        hits,
        login_transport(seen),
    )
    assert code == 0
    assert env.read_text() == (
        f"TIKTOK_CLIENT_KEY={KEY}\nTIKTOK_CLIENT_SECRET={SECRET}\nTIKTOK_REFRESH_TOKEN={REFRESH}\n"
    )
    out = capsys.readouterr().out
    assert all(x not in out for x in (SECRET, REFRESH, ACCESS, "the-code", "evil"))
    query = hits[0]
    redirect = urllib.parse.urlsplit(query["redirect_uri"][0])
    assert (
        query["client_key"] == [KEY]
        and query["scope"] == [tiktok.SCOPE]
        and query["response_type"] == ["code"]
    )
    assert redirect.hostname == "127.0.0.1" and redirect.port and redirect.path == "/callback/"
    assert query["state"][0]
    assert KEY in out and query["state"][0] in out  # the printed address carries these, and no secret
    [request] = seen
    assert str(request.url) == tiktok.TOKEN_URL
    form = urllib.parse.parse_qs(request.content.decode())
    assert form["code"] == ["the-code"] and form["redirect_uri"] == query["redirect_uri"]
    assert form["client_key"] == [KEY] and form["client_secret"] == [SECRET]


def test_the_sign_in_uses_pkce_with_a_hex_sha256_challenge(tmp_path, capsys):
    seen, hits = [], []
    code, _ = login(tmp_path, lambda q: [f"state={q['state'][0]}&code=c"], hits, login_transport(seen))
    assert code == 0
    query = hits[0]
    assert query["code_challenge_method"] == ["S256"]
    [verifier] = urllib.parse.parse_qs(seen[0].content.decode())["code_verifier"]
    assert re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier)  # TikTok's length and character rules
    assert query["code_challenge"] == [hashlib.sha256(verifier.encode()).hexdigest()]  # hex, not base64url
    assert verifier not in capsys.readouterr().out  # only the challenge is ever shown


def test_every_sign_in_makes_a_new_verifier(tmp_path):
    verifiers = []
    for i in range(2):
        seen = []
        (tmp_path / str(i)).mkdir()
        login(tmp_path / str(i), lambda q: [f"state={q['state'][0]}&code=c"], [], login_transport(seen))
        verifiers.append(urllib.parse.parse_qs(seen[0].content.decode())["code_verifier"][0])
    assert verifiers[0] != verifiers[1]


def test_the_sign_in_listens_on_this_computer_only_and_closes_its_socket(tmp_path, monkeypatch):
    made = []

    class Recording(http.server.HTTPServer):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

    monkeypatch.setattr(http.server, "HTTPServer", Recording)
    code, _ = login(tmp_path, lambda q: [f"state={q['state'][0]}&code=c"], [], login_transport([]))
    assert code == 0
    assert made[0].server_address[0] == "127.0.0.1" and made[0].socket.fileno() == -1

    def no_browser(url):
        raise RuntimeError("no browser")

    env = tmp_path / "other.env"
    assert tiktok._cmd_login(env, ask=answers(KEY), ask_secret=answers(SECRET), open_url=no_browser) == 1
    assert (
        made[1].server_address[0] == "127.0.0.1" and made[1].socket.fileno() == -1
    )  # also closed on a failure


def test_the_sign_in_listens_on_the_port_it_was_given(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    hits = []
    code, _ = login(
        tmp_path,
        lambda q: [f"state={q['state'][0]}&code=the-code"],
        hits,
        login_transport([]),
        port=port,
    )
    assert code == 0 and urllib.parse.urlsplit(hits[0]["redirect_uri"][0]).port == port


def test_a_sign_in_without_a_refresh_token_saves_nothing(tmp_path, capsys):
    hits = []
    code, env = login(
        tmp_path, lambda q: [f"state={q['state'][0]}&code=the-code"], hits, login_transport([], refresh="")
    )
    assert code == 1 and not env.exists()
    assert "no refresh token" in capsys.readouterr().out


def test_tiktok_settings_already_there_are_never_replaced(tmp_path):
    env = tmp_path / "ahmad.env"
    env.write_text("TIKTOK_CLIENT_KEY=old\n")
    assert tiktok._cmd_login(env, ask=answers(), ask_secret=answers()) == 1
    assert env.read_text() == "TIKTOK_CLIENT_KEY=old\n"


async def test_an_odd_server_error_on_the_last_chunk_is_maybe_posted(settings, conn, video):
    fake = Tiktok(conn, puts=[httpx.Response(524)])
    with pytest.raises(crosspost.MaybePosted):
        await tiktok.post(
            settings.model_copy(update=CONFIGURED), conn, video, "t", "d", transport=fake.transport
        )
    assert sent_once(fake)
