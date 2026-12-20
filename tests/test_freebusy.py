"""The calendar question before a call: one free-or-busy answer, nothing about events, and no secret in any
message. Every request goes to a fake transport; the sign-in's browser step is a request to its own loopback
address, made by the test."""

import hashlib
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from base64 import urlsafe_b64encode

import httpx
import pytest
from pydantic import SecretStr

from ahmad.core import freebusy

CLIENT = "client-id-1.apps.example"
SECRET = "client-secret-SECRET-0123"  # noqa: S105  (a fake)
REFRESH = "refresh-token-SECRET-0123"  # noqa: S105  (a fake)
ACCESS = "access-token-SECRET-0123"  # noqa: S105  (a fake)
CONFIGURED = {
    "google_calendar_client_id": CLIENT,
    "google_calendar_client_secret": SecretStr(SECRET),
    "google_calendar_refresh_token": SecretStr(REFRESH),
}


def fake(busy_list=(), *, token=None, freebusy_status=200, answer=None, seen=None):
    """A transport that plays Google's token and free/busy endpoints."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return token or httpx.Response(200, json={"access_token": ACCESS})
        body = answer if answer is not None else {"calendars": {"primary": {"busy": list(busy_list)}}}
        return httpx.Response(freebusy_status, json=body)

    return httpx.MockTransport(handler)


def test_it_is_configured_only_with_all_three_settings(settings):
    assert not freebusy.configured(settings)
    s = settings.model_copy(update=CONFIGURED)
    assert freebusy.configured(s)
    for missing, blank in (
        ("google_calendar_client_id", "  "),
        ("google_calendar_client_secret", None),
        ("google_calendar_refresh_token", SecretStr(" ")),
    ):
        assert not freebusy.configured(s.model_copy(update={missing: blank}))


def test_a_started_but_unfinished_setup_is_partial_and_an_empty_one_is_not(settings):
    assert not freebusy.partial(settings)
    s = settings.model_copy(update=CONFIGURED)
    assert not freebusy.partial(s)  # whole
    assert freebusy.partial(s.model_copy(update={"google_calendar_refresh_token": None}))
    assert freebusy.partial(settings.model_copy(update={"google_calendar_client_id": "x"}))
    assert not freebusy.partial(settings.model_copy(update={"google_calendar_client_id": "  "}))


async def test_a_busy_block_means_busy_and_none_means_free(settings):
    s = settings.model_copy(update=CONFIGURED)
    assert await freebusy.busy(s, transport=fake([{"start": "x", "end": "y"}])) is True
    assert await freebusy.busy(s, transport=fake([])) is False


async def test_it_asks_only_about_the_next_minute_of_the_primary_calendar(settings):
    seen = []
    s = settings.model_copy(update=CONFIGURED)
    await freebusy.busy(s, transport=fake(seen=seen))
    token, ask = seen
    form = urllib.parse.parse_qs(token.content.decode())
    assert form["grant_type"] == ["refresh_token"] and form["refresh_token"] == [REFRESH]
    assert ask.headers["Authorization"] == f"Bearer {ACCESS}"
    body = json.loads(ask.content)
    assert body["items"] == [{"id": "primary"}] and set(body) == {"timeMin", "timeMax", "items"}


@pytest.mark.parametrize(
    "transport",
    [
        fake(token=httpx.Response(400, json={"error": "invalid_grant"})),
        fake(token=httpx.Response(200, json={"nope": 1})),
        fake(token=httpx.Response(200, text="not json")),
        fake(freebusy_status=500),
        fake(freebusy_status=401, answer={"error": "x"}),
        fake(answer={"calendars": {"primary": {"errors": [{"reason": "notFound"}], "busy": []}}}),
        fake(answer={"calendars": {}}),
        fake(answer={"calendars": ["unexpected"]}),
        fake(answer={"calendars": "unexpected"}),
        fake(answer={"calendars": {"primary": {"busy": "yes"}}}),
        fake(answer=["not", "an", "object"]),
    ],
)
async def test_anything_but_a_clear_answer_is_unreadable(settings, transport):
    with pytest.raises(freebusy.Unreadable) as e:
        await freebusy.busy(settings.model_copy(update=CONFIGURED), transport=transport)
    assert all(x not in str(e.value) for x in (SECRET, REFRESH, ACCESS))


async def test_a_network_error_never_repeats_what_it_carries(settings):
    def boom(request):
        raise httpx.ConnectError(f"cannot reach {request.url} with {REFRESH}")

    with pytest.raises(freebusy.Unreadable) as e:
        await freebusy.busy(settings.model_copy(update=CONFIGURED), transport=httpx.MockTransport(boom))
    assert REFRESH not in str(e.value) and "googleapis" not in str(e.value)


# --- the one-time sign-in ------------------------------------------------------------------------------


def answers(*values):
    it = iter(values)
    return lambda _prompt: next(it)


def browser(callback_query, hits):
    """Plays the owner's browser: opens the redirect address Google would send them back to."""

    def open_url(url):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        hits.append(query)
        base = query["redirect_uri"][0]

        def go():
            for extra in callback_query(query):
                try:
                    urllib.request.urlopen(f"{base}/?{extra}", timeout=5).read()  # noqa: S310
                except urllib.error.HTTPError:
                    pass

        threading.Thread(target=go).start()

    return open_url


def login(tmp_path, callback_query, hits, transport, wait=5):
    env = tmp_path / "ahmad.env"
    code = freebusy._cmd_login(
        env,
        transport=transport,
        ask=answers(CLIENT),
        ask_secret=answers(SECRET),
        open_url=browser(callback_query, hits),
        wait=wait,
    )
    return code, env


def exchange_transport(seen, *, refresh=REFRESH):
    def handler(request):
        seen.append(request)
        if request.url.host == "oauth2.googleapis.com":
            form = urllib.parse.parse_qs(request.content.decode())
            if form["grant_type"] == ["authorization_code"]:
                body = {"access_token": ACCESS}
                if refresh:
                    body["refresh_token"] = refresh
                return httpx.Response(200, json=body)
            return httpx.Response(200, json={"access_token": ACCESS})
        return httpx.Response(200, json={"calendars": {"primary": {"busy": []}}})

    return httpx.MockTransport(handler)


def test_the_sign_in_saves_three_settings_and_prints_no_secret(tmp_path, capsys):
    seen, hits = [], []
    code, env = login(
        tmp_path,
        lambda q: ["state=wrong&code=evil", f"state={q['state'][0]}&code=the-code"],  # the first is ignored
        hits,
        exchange_transport(seen),
    )
    assert code == 0
    assert env.read_text() == (
        f"GOOGLE_CALENDAR_CLIENT_ID={CLIENT}\nGOOGLE_CALENDAR_CLIENT_SECRET={SECRET}\n"
        f"GOOGLE_CALENDAR_REFRESH_TOKEN={REFRESH}\n"
    )
    out = capsys.readouterr().out
    assert all(x not in out for x in (SECRET, REFRESH, ACCESS, "the-code"))
    (query,) = hits
    assert query["scope"] == [freebusy.SCOPE] and query["code_challenge_method"] == ["S256"]
    assert query["access_type"] == ["offline"] and query["redirect_uri"][0].startswith("http://127.0.0.1:")
    form = urllib.parse.parse_qs(seen[0].content.decode())  # PKCE: the verifier matches the challenge
    digest = urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest()).rstrip(b"=")
    assert digest.decode() == query["code_challenge"][0] and form["code"] == ["the-code"]


def test_a_silent_connection_does_not_block_the_sign_in(monkeypatch):
    import http.server
    import socket

    monkeypatch.setattr(freebusy._Callback, "timeout", 0.3)
    server = http.server.HTTPServer(("127.0.0.1", 0), freebusy._Callback)
    server.state = "right"
    port = server.server_port
    silent = socket.create_connection(("127.0.0.1", port))  # like Chrome's spare connection: sends nothing

    def real():
        urllib.request.urlopen(f"http://127.0.0.1:{port}/?state=right&code=the-code", timeout=5).read()  # noqa: S310

    threading.Timer(0.1, real).start()
    try:
        assert freebusy._wait_for_code(server, 5) == "the-code"
    finally:
        silent.close()
        server.server_close()


def test_a_refusal_in_the_browser_saves_nothing(tmp_path, capsys):
    code, env = login(tmp_path, lambda q: [f"state={q['state'][0]}&error=access_denied"], [], fake())
    assert code == 1 and not env.exists()
    assert "nothing saved" in capsys.readouterr().out


def test_no_sign_in_in_time_saves_nothing(tmp_path):
    code, env = login(tmp_path, lambda q: [], [], fake(), wait=0.3)
    assert code == 1 and not env.exists()


def test_a_missing_refresh_token_saves_nothing(tmp_path, capsys):
    code, env = login(
        tmp_path,
        lambda q: [f"state={q['state'][0]}&code=c"],
        [],
        exchange_transport([], refresh=None),
    )
    out = capsys.readouterr().out
    assert code == 1 and not env.exists() and "no refresh token" in out


def test_settings_already_there_are_never_replaced(tmp_path, capsys):
    env = tmp_path / "ahmad.env"
    env.write_text("GOOGLE_CALENDAR_CLIENT_ID=old\n")
    assert freebusy._cmd_login(env, ask=answers(), ask_secret=answers()) == 1
    assert env.read_text() == "GOOGLE_CALENDAR_CLIENT_ID=old\n"


def test_blank_example_lines_do_not_block_the_sign_in(tmp_path):
    env = tmp_path / "ahmad.env"
    env.write_text("GOOGLE_CALENDAR_CLIENT_ID=\nGOOGLE_CALENDAR_REFRESH_TOKEN=\n")
    seen, hits = [], []
    code = freebusy._cmd_login(
        env,
        transport=exchange_transport(seen),
        ask=answers(CLIENT),
        ask_secret=answers(SECRET),
        open_url=browser(lambda q: [f"state={q['state'][0]}&code=c"], hits),
        wait=5,
    )
    assert code == 0 and f"GOOGLE_CALENDAR_REFRESH_TOKEN={REFRESH}" in env.read_text()
