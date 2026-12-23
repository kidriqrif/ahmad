"""The ring-only call and its login command. Every client here is a fake: nothing reaches Telegram."""

import asyncio
import logging
import os
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from telethon.crypto import AuthKey
from telethon.sessions import StringSession
from telethon.tl.functions.contacts import ImportContactsRequest
from telethon.tl.functions.messages import GetDhConfigRequest, SendMessageRequest
from telethon.tl.functions.phone import DiscardCallRequest, RequestCallRequest
from telethon.tl.types import InputPeerUser, InputUser, PhoneCallDiscardReasonMissed
from telethon.tl.types.messages import DhConfig

from ahmad.core import ringer
from ahmad.core.config import Settings

API_ID = 8675309
API_HASH = "0123456789abcdef0123456789abcdef"
ACCESS = -4815162342  # an access hash is a signed 64-bit number
OWNER_ID = 777000111
CALL_ID, CALL_ACCESS = 424242, 31337
PASSWORD = "two-step-pass"  # noqa: S105  (a made-up test value)
CODE = "24680"
THREE = [GetDhConfigRequest, RequestCallRequest, DiscardCallRequest]


def _make_session() -> str:
    s = StringSession()
    s.set_dc(2, "149.154.167.51", 443)
    s.auth_key = AuthKey(os.urandom(256))
    return s.save()


SESSION = _make_session()
LEAK = f"server said {API_HASH} {SESSION} {ACCESS}"
SECRETS = [API_HASH, SESSION, str(ACCESS), PASSWORD, CODE]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """A new lock for each test (a lock that was waited on belongs to that test's event loop), and no
    ringer settings from the real environment."""
    monkeypatch.setattr(ringer, "lock", asyncio.Lock())
    for name in ("API_ID", "API_HASH", "SESSION", "OWNER_ACCESS"):
        monkeypatch.delenv(f"TELEGRAM_RINGER_{name}", raising=False)
    monkeypatch.delenv("TELEGRAM_OWNER_CHAT_ID", raising=False)


@pytest.fixture
def ready(settings):
    return settings.model_copy(
        update={
            "telegram_ringer_api_id": API_ID,
            "telegram_ringer_api_hash": SecretStr(API_HASH),
            "telegram_ringer_session": SecretStr(SESSION),
            "telegram_ringer_owner_access": ACCESS,
            "telegram_owner_chat_id": str(OWNER_ID),
        }
    )


class Tracker:
    """Counts how many calls are up at once."""

    def __init__(self):
        self.active = self.peak = self.calls = 0


class FakeClient:
    def __init__(self, *, authorized=True, fail_on=None, tracker=None, dh=None):
        self.requests = []
        self.authorized, self.fail_on = authorized, fail_on
        self.tracker = tracker or Tracker()
        self.dh = (
            dh
            if dh is not None
            else DhConfig(g=3, p=(2**2048 - 159).to_bytes(256, "big"), version=1, random=b"")
        )
        self.connects = self.disconnects = 0
        self.placed = asyncio.Event()
        self.requested = asyncio.Event()  # the call request has been sent
        self.discarding = asyncio.Event()  # the hang-up has been sent
        self.hold_call = self.hold_discard = None  # an Event: that answer waits until it is set

    async def connect(self):
        self.connects += 1

    async def disconnect(self):
        self.disconnects += 1

    async def is_user_authorized(self):
        return self.authorized

    async def __call__(self, request):
        self.requests.append(request)
        if type(request) is self.fail_on:
            raise RuntimeError(LEAK)
        if isinstance(request, GetDhConfigRequest):
            return self.dh
        if isinstance(request, RequestCallRequest):
            self.requested.set()
            if self.hold_call:
                await self.hold_call.wait()
            t = self.tracker
            t.active, t.calls = t.active + 1, t.calls + 1
            t.peak = max(t.peak, t.active)
            self.placed.set()
            return SimpleNamespace(phone_call=SimpleNamespace(id=CALL_ID, access_hash=CALL_ACCESS))
        if isinstance(request, DiscardCallRequest):
            self.discarding.set()
            if self.hold_discard:
                await self.hold_discard.wait()
            self.tracker.active -= 1
        return True

    def kinds(self):
        return [type(r) for r in self.requests]


def factory(client):
    return lambda s: client


# --- configured ---

BREAKS = {
    "api id zero": {"telegram_ringer_api_id": 0},
    "api id negative": {"telegram_ringer_api_id": -5},
    "no api hash": {"telegram_ringer_api_hash": None},
    "blank api hash": {"telegram_ringer_api_hash": SecretStr("  ")},
    "no session": {"telegram_ringer_session": None},
    "blank session": {"telegram_ringer_session": SecretStr("")},
    "no access hash": {"telegram_ringer_owner_access": 0},
    "no owner id": {"telegram_owner_chat_id": ""},
    "owner id not positive": {"telegram_owner_chat_id": "-5"},
    "owner id not a number": {"telegram_owner_chat_id": "me"},
    "owner id over 64 bits": {"telegram_owner_chat_id": str(2**63)},
    "access hash over 64 bits": {"telegram_ringer_owner_access": 2**64},
    "negative access hash over 64 bits": {"telegram_ringer_owner_access": -(2**63)},
}


def test_configured_when_everything_is_set(ready):
    assert ringer.configured(ready)  # the access hash here is negative, which is valid


@pytest.mark.parametrize("update", BREAKS.values(), ids=BREAKS.keys())
def test_configured_needs_every_setting(ready, update):
    assert not ringer.configured(ready.model_copy(update=update))


def test_the_largest_64_bit_hashes_are_accepted(ready):
    for access in (2**63 - 1, -(2**63 - 1)):
        assert ringer.configured(ready.model_copy(update={"telegram_ringer_owner_access": access}))


async def test_a_hash_too_big_for_64_bits_places_no_call(ready):
    big = ready.model_copy(update={"telegram_ringer_owner_access": 2**64})
    assert ringer._missing(big) == ["TELEGRAM_RINGER_OWNER_ACCESS"]  # only the name, never the value
    c = FakeClient()
    with pytest.raises(ringer.RingFailed, match="not set up"):
        await ringer.ring(big, client_factory=factory(c), wait=0)
    assert c.requests == [] and c.connects == 0


def test_telethon_is_silenced_so_it_cannot_log_a_request(caplog):
    log = logging.getLogger(
        "telethon.network.mtprotosender"
    )  # where "Request caused struct.error" comes from
    log.error("Request caused struct.error: %s", f"access_hash={ACCESS}")
    assert not log.isEnabledFor(logging.ERROR) and caplog.records == []


async def test_ring_refuses_when_not_configured(settings):
    c = FakeClient()
    with pytest.raises(ringer.RingFailed, match="not set up"):
        await ringer.ring(settings, client_factory=factory(c), wait=0)
    assert c.requests == [] and c.connects == 0


# --- ring ---


async def test_ring_sends_exactly_the_three_requests(ready):
    # The fake sees only what ring() asks for. The real client also makes its normal connection requests
    # (GetUsers, GetState, GetDifference), but ring() sends or reads no message.
    c = FakeClient()
    await ringer.ring(ready, client_factory=factory(c), wait=0)
    assert c.kinds() == THREE
    assert SendMessageRequest not in c.kinds()
    assert c.connects == 1 and c.disconnects == 1
    dh, call, discard = c.requests
    assert (dh.version, dh.random_length) == (0, 256)
    assert isinstance(call.user_id, InputUser)
    assert (call.user_id.user_id, call.user_id.access_hash) == (OWNER_ID, ACCESS)
    assert len(call.g_a_hash) == 32
    assert call.video is False
    assert 0 <= call.random_id < 2**31
    assert call.protocol.min_layer == 65 and call.protocol.max_layer == 92
    assert (discard.peer.id, discard.peer.access_hash) == (CALL_ID, CALL_ACCESS)
    assert isinstance(discard.reason, PhoneCallDiscardReasonMissed)
    assert discard.duration == 0


async def test_ring_waits_before_hanging_up(ready, monkeypatch):
    c, slept = FakeClient(), []
    real = asyncio.sleep

    async def spy(delay):
        slept.append((delay, c.kinds()))
        await real(0)

    monkeypatch.setattr(asyncio, "sleep", spy)
    await ringer.ring(ready, client_factory=factory(c), wait=30)
    assert slept == [(30, [GetDhConfigRequest, RequestCallRequest])]  # the hang-up comes after the wait
    assert ringer.RING_SECONDS == 30


async def test_real_client_receives_no_updates(ready, monkeypatch):
    made = {}

    class TG(FakeClient):
        def __init__(self, *args, **kwargs):
            super().__init__()
            made["args"], made["kwargs"] = args, kwargs

    monkeypatch.setattr(ringer, "TelegramClient", TG)
    await ringer.ring(ready, wait=0)
    session, api_id, api_hash = made["args"]
    assert isinstance(session, StringSession) and session.save() == SESSION
    assert (api_id, api_hash) == (API_ID, API_HASH)
    assert made["kwargs"] == {
        "receive_updates": False,
        "connection_retries": 1,
        "request_retries": 1,
        "timeout": 10,
    }


async def test_client_listen_flag_sets_receive_updates(ready, monkeypatch):
    made = []

    def fake(*args, **kwargs):
        made.append((args, kwargs))
        return FakeClient()

    monkeypatch.setattr(ringer, "TelegramClient", fake)
    ringer.client(ready)  # the plain ring never listens
    ringer.client(ready, listen=False)
    ringer.client(ready, listen=True)  # only the two-way call child asks for updates
    assert [kw["receive_updates"] for _, kw in made] == [False, False, True]
    first, _, last = made
    assert first[1] == made[1][1] and first[0][1:] == made[1][0][1:]  # the default is listen=False
    assert last[0][0].save() == SESSION and last[0][1:] == (API_ID, API_HASH)
    for _, kwargs in made:  # everything else about the client is the same either way
        assert {k: v for k, v in kwargs.items() if k != "receive_updates"} == {
            "connection_retries": 1,
            "request_retries": 1,
            "timeout": 10,
        }
    with pytest.raises(TypeError):
        ringer.client(ready, True)  # listen must be named


async def test_client_builds_a_real_telethon_client_with_updates_on_or_off(ready):
    assert ringer.client(ready)._no_updates is True  # no updates: it cannot hear a call or anything else
    assert ringer.client(ready, listen=True)._no_updates is False


async def test_ring_locked_runs_under_the_callers_lock(ready):
    c, other = FakeClient(), FakeClient()
    async with ringer.lock:  # what callctl.place holds for a whole call
        await asyncio.wait_for(ringer.ring_locked(ready, client_factory=factory(c), wait=0), 5)
        assert c.kinds() == THREE and c.connects == 1 and c.disconnects == 1
        assert ringer.lock.locked()  # ring_locked neither took the lock again nor let it go
        plain = asyncio.create_task(ringer.ring(ready, client_factory=factory(other), wait=0))
        await asyncio.sleep(0.05)
        assert not plain.done() and other.requests == []  # the plain ring waits for whoever holds the lock
    await asyncio.wait_for(plain, 5)
    assert other.kinds() == THREE and not ringer.lock.locked()


async def test_ring_locked_keeps_the_ring_behaviour(ready):
    with pytest.raises(ringer.RingFailed, match="not set up"):
        await ringer.ring_locked(ready.model_copy(update={"telegram_ringer_api_id": 0}), wait=0)
    c = FakeClient(fail_on=RequestCallRequest)
    with pytest.raises(ringer.RingFailed) as e:
        await ringer.ring_locked(ready, client_factory=factory(c), wait=0)
    assert str(e.value) == "ring failed: RuntimeError" and c.disconnects == 1
    assert not ringer.lock.locked()  # it never took the lock
    c = FakeClient()
    task = asyncio.create_task(ringer.ring_locked(ready, client_factory=factory(c), wait=60))
    await asyncio.wait_for(c.placed.wait(), 5)
    task.cancel()  # a halt still hangs up and disconnects
    with pytest.raises(asyncio.CancelledError):
        await task
    assert c.kinds() == THREE and c.disconnects == 1


async def test_a_ring_that_cannot_work_does_not_wait_for_the_lock(ready):
    async with ringer.lock:  # a two-way call is running
        with pytest.raises(ringer.RingFailed, match="not set up"):
            await asyncio.wait_for(ringer.ring(ready.model_copy(update={"telegram_ringer_api_id": 0})), 1)


def test_owner_returns_id_and_access(ready):
    assert ringer.owner(ready) == (OWNER_ID, ACCESS)  # the access hash is negative here, and kept as it is
    assert ringer.owner(ready.model_copy(update={"telegram_owner_chat_id": f" {OWNER_ID} "})) == (
        OWNER_ID,
        ACCESS,
    )


def test_owner_refuses_when_the_ringer_is_not_set_up(ready):
    for update in BREAKS.values():
        with pytest.raises(ringer.RingFailed) as e:
            ringer.owner(ready.model_copy(update=update))
        assert str(e.value) == "the ringer is not set up"  # a fixed message: no id, no hash


async def test_not_signed_in_sends_nothing(ready):
    c = FakeClient(authorized=False)
    with pytest.raises(ringer.RingFailed, match="the ringer is not signed in"):
        await ringer.ring(ready, client_factory=factory(c), wait=0)
    assert c.requests == []
    assert c.disconnects == 1


async def test_unexpected_dh_answer_is_refused(ready):
    c = FakeClient(dh=SimpleNamespace(g=3, p=b"\x07"))
    with pytest.raises(ringer.RingFailed, match="unexpected answer"):
        await ringer.ring(ready, client_factory=factory(c), wait=0)
    assert c.kinds() == [GetDhConfigRequest]
    assert c.disconnects == 1


@pytest.mark.parametrize("fail_on", [GetDhConfigRequest, RequestCallRequest])
async def test_any_error_becomes_a_fixed_message(ready, fail_on):
    c = FakeClient(fail_on=fail_on)
    with pytest.raises(ringer.RingFailed) as e:
        await ringer.ring(ready, client_factory=factory(c), wait=0)
    assert str(e.value) == "ring failed: RuntimeError"
    assert e.value.__cause__ is None and e.value.__suppress_context__
    for secret in (API_HASH, SESSION, str(ACCESS)):
        assert secret not in str(e.value)
    assert c.disconnects == 1
    assert DiscardCallRequest not in c.kinds()  # no call was placed, so there is nothing to hang up
    await ringer.ring(ready, client_factory=factory(FakeClient()), wait=0)  # and the lock was let go


async def test_connect_and_factory_errors_are_fixed_messages(ready):
    class Unreachable(FakeClient):
        async def connect(self):
            raise OSError(LEAK)

    c = Unreachable()
    with pytest.raises(ringer.RingFailed) as e:
        await ringer.ring(ready, client_factory=factory(c), wait=0)
    assert str(e.value) == "ring failed: OSError" and c.requests == [] and c.disconnects == 1

    def broken(s):
        raise ValueError(LEAK)

    with pytest.raises(ringer.RingFailed) as e:
        await ringer.ring(ready, client_factory=broken, wait=0)
    assert str(e.value) == "ring failed: ValueError"


async def test_error_while_ringing_still_hangs_up(ready, monkeypatch):
    c = FakeClient()
    real = asyncio.sleep

    async def boom(delay):
        monkeypatch.setattr(asyncio, "sleep", real)
        raise OSError(LEAK)

    monkeypatch.setattr(asyncio, "sleep", boom)
    with pytest.raises(ringer.RingFailed) as e:
        await ringer.ring(ready, client_factory=factory(c), wait=5)
    assert str(e.value) == "ring failed: OSError"
    assert c.kinds() == THREE and c.disconnects == 1


async def test_cancel_hangs_up_and_disconnects(ready):
    c = FakeClient()
    task = asyncio.create_task(ringer.ring(ready, client_factory=factory(c), wait=60))
    await asyncio.wait_for(c.placed.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert c.kinds() == THREE and c.disconnects == 1
    assert not ringer.lock.locked()


async def test_a_second_halt_does_not_skip_the_hang_up_or_the_disconnect(ready):
    c = FakeClient()
    c.hold_discard = asyncio.Event()
    task = asyncio.create_task(ringer.ring(ready, client_factory=factory(c), wait=60))
    await asyncio.wait_for(c.placed.wait(), 5)
    task.cancel()
    await asyncio.wait_for(c.discarding.wait(), 5)  # the hang-up is under way
    task.cancel()  # a second halt, in the middle of it
    asyncio.get_running_loop().call_later(0.05, c.hold_discard.set)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert c.kinds() == THREE and c.disconnects == 1  # the cancel was re-raised, after both steps were done
    assert not ringer.lock.locked()


async def test_a_call_placed_while_the_halt_arrives_is_still_hung_up(ready):
    c = FakeClient()
    c.hold_call = asyncio.Event()
    task = asyncio.create_task(ringer.ring(ready, client_factory=factory(c), wait=60))
    await asyncio.wait_for(c.requested.wait(), 5)
    task.cancel()  # the halt comes while Telegram is still answering the call request
    asyncio.get_running_loop().call_later(0.05, c.hold_call.set)  # and the answer comes a moment later
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert c.kinds() == THREE and c.disconnects == 1
    assert (c.requests[2].peer.id, c.requests[2].peer.access_hash) == (CALL_ID, CALL_ACCESS)


async def test_a_call_request_that_is_never_answered_is_given_up(ready, monkeypatch):
    monkeypatch.setattr(ringer, "REPLY_SECONDS", 0.05)
    c = FakeClient()
    c.hold_call = asyncio.Event()  # never set
    with pytest.raises(TimeoutError):  # the 90 second limit of the alert loop, made short
        await asyncio.wait_for(ringer.ring(ready, client_factory=factory(c), wait=60), 0.05)
    assert c.kinds() == [GetDhConfigRequest, RequestCallRequest] and c.disconnects == 1
    assert not ringer.lock.locked()


async def test_a_failed_hang_up_is_ignored(ready):
    c = FakeClient(fail_on=DiscardCallRequest)  # the other side may have declined already
    await ringer.ring(ready, client_factory=factory(c), wait=0)
    assert c.kinds() == THREE and c.disconnects == 1


async def test_two_rings_are_one_call_at_a_time(ready):
    t = Tracker()
    await asyncio.gather(
        ringer.ring(ready, client_factory=lambda s: FakeClient(tracker=t), wait=0),
        ringer.ring(ready, client_factory=lambda s: FakeClient(tracker=t), wait=0),
    )
    assert t.calls == 2 and t.peak == 1


# --- login ---


class FakeLogin:
    def __init__(self, found_id=OWNER_ID, fail=False, access=ACCESS):
        self.found_id, self.fail, self.access = found_id, fail, access
        self.session = SimpleNamespace(save=lambda: SESSION)
        self.requests, self.looked_up, self.disconnects = [], None, 0

    async def start(self, phone, code_callback, password):
        if self.fail:
            raise RuntimeError(LEAK)
        self.phone, self.code, self.password = phone, code_callback(), password()

    async def get_input_entity(self, ref):
        self.looked_up = ref
        return InputPeerUser(self.found_id, self.access)

    async def __call__(self, request):
        self.requests.append(request)
        return SimpleNamespace(users=[SimpleNamespace(id=self.found_id, access_hash=self.access)])

    async def disconnect(self):
        self.disconnects += 1


class Answers:
    """Stands in for input() and getpass(): the answers come in the order the questions are asked."""

    def __init__(self, owner_ref="@owner_handle", api_id=str(API_ID)):
        self.plain = deque([api_id, "+15550001111", str(OWNER_ID), owner_ref, CODE])
        self.secret = deque([API_HASH, PASSWORD])

    def ask(self, prompt):
        return self.plain.popleft()

    def ask_secret(self, prompt):
        return self.secret.popleft()


def login(path, client, answers=None):
    a = answers or Answers()
    made = {}

    def make(api_id, api_hash):
        made["args"] = (api_id, api_hash)
        return client

    code = ringer._cmd_login(path, client_factory=make, ask=a.ask, ask_secret=a.ask_secret)
    return code, made


def test_login_saves_four_settings_and_prints_no_value(tmp_path, capsys):
    env = tmp_path / "new folder" / "ahmad.env"  # the folder does not exist yet
    c = FakeLogin()
    code, made = login(env, c)
    out = capsys.readouterr()
    assert code == 0
    assert env.read_text("utf-8").splitlines() == [
        f"TELEGRAM_RINGER_API_ID={API_ID}",
        f"TELEGRAM_RINGER_API_HASH={API_HASH}",
        f"TELEGRAM_RINGER_SESSION={SESSION}",
        f"TELEGRAM_RINGER_OWNER_ACCESS={ACCESS}",
    ]
    assert made["args"] == (API_ID, API_HASH)
    assert (c.phone, c.code, c.password) == (
        "+15550001111",
        CODE,
        PASSWORD,
    )  # the code is asked, the password is hidden
    assert c.looked_up == "@owner_handle" and c.requests == [] and c.disconnects == 1
    assert "saved 4 settings" in out.out and "import-env" in out.out
    for value in (*SECRETS, str(API_ID), str(OWNER_ID)):
        assert value not in out.out + out.err
    s = Settings(_env_file=env, telegram_owner_chat_id=str(OWNER_ID))  # and the settings read it back
    assert ringer.configured(s)


def test_login_by_phone_imports_the_contact(tmp_path):
    env = tmp_path / "ahmad.env"
    c = FakeLogin()
    code, _ = login(env, c, Answers(owner_ref="+1 555 000 2222"))
    assert code == 0 and c.looked_up is None
    (req,) = c.requests
    assert isinstance(req, ImportContactsRequest)
    assert [x.phone for x in req.contacts] == ["+15550002222"]


def test_login_appends_without_touching_what_is_there(tmp_path):
    env = tmp_path / "ahmad.env"
    before = (
        "NVIDIA_API_KEY=abc\nTELEGRAM_RINGER_API_ID=\nTELEGRAM_BOT_TOKEN=tok"  # blank keys from the example
    )
    env.write_bytes(before.encode())
    code, _ = login(env, FakeLogin())
    assert code == 0
    lines = env.read_text("utf-8").split("\n")
    assert lines[:3] == before.split("\n")
    assert lines[3].startswith("TELEGRAM_RINGER_API_ID=") and lines[-1] == ""
    assert b"\r" not in env.read_bytes()
    s = Settings(_env_file=env, telegram_owner_chat_id=str(OWNER_ID))
    assert ringer.configured(s)  # the later value beats the blank one


def test_login_with_another_id_saves_nothing(tmp_path, capsys):
    env = tmp_path / "folder" / "ahmad.env"
    code, _ = login(env, FakeLogin(found_id=OWNER_ID + 1))
    out = capsys.readouterr()
    assert code != 0
    assert "that account is not the id you gave" in out.out
    assert not env.parent.exists()
    for value in SECRETS:
        assert value not in out.out + out.err


@pytest.mark.parametrize("access", [None, 0, 2**64])
@pytest.mark.parametrize("owner_ref", ["@owner_handle", "+1 555 000 2222"])  # by name, and by phone
def test_login_without_a_usable_access_hash_saves_nothing(tmp_path, capsys, access, owner_ref):
    env = tmp_path / "folder" / "ahmad.env"
    code, _ = login(env, FakeLogin(access=access), Answers(owner_ref=owner_ref))
    out = capsys.readouterr()
    assert code != 0 and not env.parent.exists()
    assert "no usable access hash" in out.out and "None" not in out.out
    for value in SECRETS:
        assert value not in out.out + out.err


@pytest.mark.parametrize("line", ["TELEGRAM_RINGER_SESSION=old", "export telegram_ringer_api_id = 5"])
def test_login_never_overwrites_an_existing_setting(tmp_path, capsys, line):
    env = tmp_path / "ahmad.env"
    env.write_text(f"# note\n{line}\n", "utf-8")

    def nothing(prompt):
        raise AssertionError("asked a question before refusing")

    code = ringer._cmd_login(env, client_factory=lambda *a: FakeLogin(), ask=nothing, ask_secret=nothing)
    assert code != 0 and env.read_text("utf-8") == f"# note\n{line}\n"
    assert "TELEGRAM_RINGER_" in capsys.readouterr().out


def test_login_failure_prints_only_the_error_type(tmp_path, capsys):
    env = tmp_path / "ahmad.env"
    c = FakeLogin(fail=True)
    code, _ = login(env, c)
    out = capsys.readouterr()
    assert code != 0 and not env.exists() and c.disconnects == 1
    assert "login failed: RuntimeError" in out.out
    assert LEAK not in out.out + out.err


def test_login_needs_whole_numbers(tmp_path):
    env = tmp_path / "ahmad.env"
    code, made = login(env, FakeLogin(), Answers(api_id="not a number"))
    assert code != 0 and not env.exists() and made == {}


# --- the settings ---


@pytest.mark.parametrize("name", ["TELEGRAM_RINGER_API_ID", "TELEGRAM_RINGER_OWNER_ACCESS"])
@pytest.mark.parametrize("bad", ["-98765x4321", "12.5", "0x10", "1 2", "--5", "9" * 5000, "٣x"])
def test_a_malformed_ringer_number_turns_the_ring_off_without_stopping_core(tmp_path, monkeypatch, name, bad):
    monkeypatch.setenv(name, bad)  # from the environment
    s = Settings(_env_file=None)
    assert getattr(s, name.lower()) == 0 and name in ringer._missing(s)
    monkeypatch.delenv(name)
    env = tmp_path / "ahmad.env"
    env.write_text(f"{name}={bad}\n", "utf-8")  # and from the file
    s = Settings(_env_file=env)
    assert getattr(s, name.lower()) == 0 and name in ringer._missing(s)
    assert bad not in str(ringer._missing(s))


def test_plain_ringer_numbers_still_read(monkeypatch):
    monkeypatch.setenv("TELEGRAM_RINGER_API_ID", " 8675309 ")
    monkeypatch.setenv("TELEGRAM_RINGER_OWNER_ACCESS", f"{ACCESS}")
    s = Settings(_env_file=None)
    assert (s.telegram_ringer_api_id, s.telegram_ringer_owner_access) == (API_ID, ACCESS)


@pytest.mark.parametrize("on", ["1", "true", "True", " TRUE ", "yes", "on", "y", "t"])
def test_ahmad_calls_is_on_only_when_clearly_on(monkeypatch, on):
    monkeypatch.setenv("AHMAD_CALLS", on)
    assert Settings(_env_file=None).ahmad_calls is True


@pytest.mark.parametrize(
    "off", ["", "  ", "0", "false", "no", "off", "2", "maybe", "enabled", "1 2", "9" * 5000]
)
def test_ahmad_calls_blank_or_unclear_is_off_and_never_stops_core(tmp_path, monkeypatch, off):
    monkeypatch.setenv("AHMAD_CALLS", off)
    assert Settings(_env_file=None).ahmad_calls is False  # from the environment
    monkeypatch.delenv("AHMAD_CALLS")
    env = tmp_path / "ahmad.env"
    env.write_text(f"AHMAD_CALLS={off}\n", "utf-8")
    assert Settings(_env_file=env).ahmad_calls is False  # and from the file


def test_ahmad_calls_defaults_to_off_and_reads_from_the_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("AHMAD_CALLS", raising=False)
    assert Settings(_env_file=None).ahmad_calls is False
    env = tmp_path / "ahmad.env"
    env.write_text("AHMAD_CALLS=1\n", "utf-8")
    assert Settings(_env_file=env).ahmad_calls is True
    assert Settings(_env_file=None, ahmad_calls=True).ahmad_calls is True
    assert Settings(_env_file=None, ahmad_calls=False).ahmad_calls is False
    monkeypatch.setenv("AHMAD_CALLS", "0")  # the environment wins over the file
    assert Settings(_env_file=env).ahmad_calls is False


def test_calls_dir_is_next_to_notes_and_files_under_the_work_folder(settings):
    assert settings.calls_dir == settings.ahmad_work / "calls"
    assert settings.calls_dir.parent == settings.video_dir.parent


def test_the_example_file_shows_ahmad_calls_commented_out():
    example = Path(__file__).parents[1] / "ops" / "ahmad.env.example"
    lines = example.read_text("utf-8").splitlines()
    assert "#AHMAD_CALLS=1" in lines  # off until the owner removes the # (and has done the other steps)
    assert not any(line.startswith("AHMAD_CALLS") for line in lines)


def test_the_settings_repr_shows_no_ringer_secret(ready):
    shown = repr(ready) + str(ready)
    assert "telegram_ringer_api_id" in shown  # so this is the real repr
    for secret in (API_HASH, SESSION, str(ACCESS)):
        assert secret not in shown


def test_a_value_that_does_not_parse_is_not_repeated_in_the_error():
    with pytest.raises(ValueError) as e:
        Settings(_env_file=None, ahmad_lat="oops-secret-looking")
    assert "ahmad_lat" in str(e.value) and "oops-secret-looking" not in str(e.value) + repr(e.value)


# --- ring command ---


def write_env(path, **keys):
    path.write_text("".join(f"{k}={v}\n" for k, v in keys.items()), "utf-8")


FULL = {
    "TELEGRAM_OWNER_CHAT_ID": OWNER_ID,
    "TELEGRAM_RINGER_API_ID": API_ID,
    "TELEGRAM_RINGER_API_HASH": API_HASH,
    "TELEGRAM_RINGER_SESSION": SESSION,
    "TELEGRAM_RINGER_OWNER_ACCESS": ACCESS,
}


def test_ring_command_says_what_is_missing(tmp_path, capsys):
    env = tmp_path / "ahmad.env"
    write_env(env, TELEGRAM_OWNER_CHAT_ID=OWNER_ID, TELEGRAM_RINGER_API_ID=API_ID)
    assert ringer.main(["ring", "--env-file", str(env)]) != 0
    out = capsys.readouterr().out
    assert "TELEGRAM_RINGER_SESSION" in out and "TELEGRAM_RINGER_API_HASH" in out
    assert "TELEGRAM_OWNER_CHAT_ID" not in out and str(API_ID) not in out


def test_ring_command_reads_the_example_file_as_not_set_up(capsys):
    example = (
        Path(__file__).parents[1] / "ops" / "ahmad.env.example"
    )  # its blank numbers must not break Settings
    assert ringer.main(["ring", "--env-file", str(example)]) != 0
    assert "missing" in capsys.readouterr().out


def test_ring_command_rings_and_reports(tmp_path, capsys):
    env = tmp_path / "ahmad.env"
    write_env(env, **FULL)
    c = FakeClient()
    assert ringer._cmd_ring(env, client_factory=factory(c), wait=0) == 0
    out = capsys.readouterr().out
    assert "ringing the owner for 0 seconds" in out and "the call has ended" in out
    assert c.kinds() == THREE


def test_ring_command_asks_for_the_owner_id_when_only_that_is_missing(tmp_path, capsys):
    """After login the staging file has the four ringer keys but not the owner's id (imported long ago)."""
    env = tmp_path / "ahmad.env"
    write_env(env, **{k: v for k, v in FULL.items() if k != "TELEGRAM_OWNER_CHAT_ID"})
    c = FakeClient()
    asked = []
    code = ringer._cmd_ring(
        env, client_factory=factory(c), wait=0, ask=lambda question: asked.append(question) or f" {OWNER_ID} "
    )
    assert code == 0 and len(asked) == 1 and c.kinds() == THREE
    assert c.requests[1].user_id.user_id == int(OWNER_ID)  # the ring goes to the id that was typed
    out = capsys.readouterr().out
    for value in SECRETS:
        assert value not in out


def test_ring_command_does_not_ask_when_more_is_missing(tmp_path):
    env = tmp_path / "ahmad.env"
    write_env(env, TELEGRAM_RINGER_API_ID=API_ID)

    def never(question):
        raise AssertionError("asked")

    assert ringer._cmd_ring(env, ask=never) != 0


def test_ring_command_prints_only_the_fixed_failure(tmp_path, capsys):
    env = tmp_path / "ahmad.env"
    write_env(env, **FULL)
    c = FakeClient(fail_on=RequestCallRequest)
    assert ringer._cmd_ring(env, client_factory=factory(c), wait=0) != 0
    out = capsys.readouterr()
    assert "ring failed: RuntimeError" in out.out
    for value in SECRETS:
        assert value not in out.out + out.err


def test_ring_command_hides_an_invalid_setting(tmp_path, capsys):
    env = tmp_path / "ahmad.env"
    write_env(env, TELEGRAM_RINGER_API_ID="12x-secret-looking")
    assert ringer.main(["ring", "--env-file", str(env)]) != 0
    assert "secret-looking" not in capsys.readouterr().out
