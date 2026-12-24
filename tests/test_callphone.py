"""The real phone (callproc.TelegramPhone and open_phone) on stand-in pytgcalls, ntgcalls and Telethon
modules. Nothing here reaches Telegram. How it behaves against the real libraries is unverified: see the
list at the end of spec/SPEC-calls-api-notes.md."""

import asyncio
import logging
import sys
from types import SimpleNamespace

import fakephone as fp
import pytest
from telethon.tl import types as tl

from ahmad.core import callproc, callproto, ringer
from ahmad.core.callproc import CallFailed, TelegramPhone

LEAK = "zq-exception-marker access hash and server text"


@pytest.fixture
def calls_cls(monkeypatch):
    return fp.install(monkeypatch)


def make_phone(calls_cls):
    client = fp.FakeClient()
    calls = calls_cls(client)
    return TelegramPhone(client, calls, fp.OWNER_ID, fp.lib()), calls, client


def handler(calls, index):
    return calls.handlers[index][1]


def frames(chat_id, *pcm):
    return fp.StreamFrames(chat_id, [SimpleNamespace(frame=p) for p in pcm])


# --- dial ---


class BusyAndDeclined(fp.CallBusy, fp.CallDeclined):
    """A busy discard carries the plain discarded flag as well: the busy test must come first."""


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (fp.CallBusy(), "busy"),
        (BusyAndDeclined(), "busy"),
        (fp.CallDeclined(), "declined"),
        (fp.TimedOutAnswer(), "no_answer"),
        (fp.TelegramServerError(LEAK), "media_failed"),
        (RuntimeError(LEAK), "ring_failed"),
        (OSError(LEAK), "ring_failed"),
    ],
)
async def test_dial_errors_map_to_fixed_codes(calls_cls, error, reason):
    phone, calls, _ = make_phone(calls_cls)
    calls.play_error = error
    with pytest.raises(CallFailed) as caught:
        await phone.dial()
    assert caught.value.reason == reason
    assert LEAK not in repr(caught.value) and caught.value.__cause__ is None  # nothing of the cause is kept
    assert "record" not in calls.log  # no recording for a call that never connected


async def test_dial_plays_24khz_mono_with_a_ring_timeout_and_then_records_16khz(calls_cls):
    phone, calls, _ = make_phone(calls_cls)
    await phone.dial()
    assert calls.log == ["play", "record"]
    ((chat, stream, config),) = calls.played
    assert chat == fp.OWNER_ID
    assert stream.media_path is fp.ExternalMedia.AUDIO  # audio comes from send_frame, there is no file
    assert (stream.audio_parameters.bitrate, stream.audio_parameters.channels) == (24000, 1)
    assert stream.video_flags is fp.MediaStream.Flags.IGNORE
    assert config.timeout == callproto.RING_SECONDS
    ((chat, record, _),) = calls.recorded
    assert chat == fp.OWNER_ID and record.audio is True
    assert (record.audio_parameters.bitrate, record.audio_parameters.channels) == (16000, 1)


async def test_a_failed_record_is_media_failed(calls_cls):
    phone, calls, _ = make_phone(calls_cls)
    calls.record_error = RuntimeError(LEAK)
    with pytest.raises(CallFailed) as caught:
        await phone.dial()
    assert caught.value.reason == "media_failed" and LEAK not in repr(caught.value)


# --- send, hang up, close ---


async def test_send_goes_to_the_microphone_of_the_owner_call(calls_cls):
    phone, calls, _ = make_phone(calls_cls)
    await phone.send(b"\x01\x00" * 240)
    assert calls.frames == [(fp.OWNER_ID, fp.Device.MICROPHONE, b"\x01\x00" * 240)]


async def test_a_failed_send_is_media_failed(calls_cls):
    phone, calls, _ = make_phone(calls_cls)
    calls.send_error = RuntimeError(LEAK)
    with pytest.raises(CallFailed) as caught:
        await phone.send(b"\0" * 480)
    assert caught.value.reason == "media_failed" and LEAK not in repr(caught.value)


async def test_hang_up_and_close_never_raise(calls_cls):
    phone, calls, client = make_phone(calls_cls)

    async def fails(*a, **k):
        raise RuntimeError(LEAK)

    client.disconnect = fails
    await phone.hang_up()  # leave_call raises NotInCallError: the owner hung up first
    await phone.close()
    assert "leave_call" in calls.log


async def test_close_disconnects_the_client(calls_cls):
    phone, _, client = make_phone(calls_cls)
    await client.connect()
    await phone.close()
    assert client.log[-1] == "disconnect" and not client.connected


# --- the two handlers ---


async def test_incoming_frames_of_the_owner_are_queued_and_other_chats_are_ignored(calls_cls):
    phone, calls, _ = make_phone(calls_cls)
    await handler(calls, 0)(None, frames(fp.OWNER_ID, b"a", b"b"))
    await handler(calls, 0)(None, frames(fp.OWNER_ID + 1, b"stranger"))
    assert [phone.heard.get_nowait(), phone.heard.get_nowait()] == [b"a", b"b"]
    assert phone.heard.empty()


async def test_the_backlog_drops_the_oldest_frame(calls_cls, monkeypatch):
    monkeypatch.setattr(callproc, "HEARD_BACKLOG", 3)
    phone, calls, _ = make_phone(calls_cls)
    await handler(calls, 0)(None, frames(fp.OWNER_ID, b"1", b"2", b"3", b"4", b"5"))
    assert [phone.heard.get_nowait() for _ in range(phone.heard.qsize())] == [b"3", b"4", b"5"]


async def test_a_discard_by_the_owner_chat_sets_hung_up(calls_cls):
    phone, calls, _ = make_phone(calls_cls)
    update = fp.ChatUpdate(fp.OWNER_ID + 1, fp.ChatUpdate.Status.DISCARDED_CALL)
    await handler(calls, 1)(None, update)
    assert not phone.hung_up.is_set()  # another chat
    await handler(calls, 1)(None, fp.ChatUpdate(fp.OWNER_ID, fp.ChatUpdate.Status.DISCARDED_CALL))
    assert phone.hung_up.is_set()


async def test_a_discard_without_a_chat_attribute_counts(calls_cls):
    # the name of the attribute is unverified: when it is missing, every discard is taken as the owner's
    phone, calls, _ = make_phone(calls_cls)
    await handler(calls, 1)(None, SimpleNamespace())
    assert phone.hung_up.is_set()


# --- open_phone ---


def use_client(monkeypatch, client):
    monkeypatch.setattr(ringer, "client", lambda s, *, listen=False: client)


async def test_open_phone_without_ringer_settings_is_not_configured(settings, monkeypatch, calls_cls):
    use_client(monkeypatch, fp.FakeClient())
    with pytest.raises(CallFailed) as caught:
        await callproc.open_phone(settings)
    assert caught.value.reason == "not_configured"
    assert calls_cls.instances == []


async def test_open_phone_not_signed_in_disconnects_and_never_starts_pytgcalls(
    settings, monkeypatch, calls_cls
):
    client = fp.FakeClient(authorized=False)
    use_client(monkeypatch, client)
    with pytest.raises(CallFailed) as caught:
        await callproc.open_phone(fp.ringer_settings(settings))
    assert caught.value.reason == "not_signed_in"
    assert client.log == ["connect", "authorized?", "disconnect"]
    assert calls_cls.instances == [] and not client.connected


@pytest.mark.parametrize("module", ["pytgcalls", "ntgcalls", "pytgcalls.types.raw"])
async def test_a_missing_calls_extra_is_an_internal_error(settings, monkeypatch, calls_cls, module):
    monkeypatch.setitem(sys.modules, module, None)  # an import of it fails with ImportError
    with pytest.raises(CallFailed) as caught:
        await callproc.open_phone(fp.ringer_settings(settings))
    assert caught.value.reason == "internal_error"


async def test_a_connect_failure_is_an_internal_error_without_the_text(settings, monkeypatch, calls_cls):
    client = fp.FakeClient(connect_error=OSError(LEAK))
    use_client(monkeypatch, client)
    with pytest.raises(CallFailed) as caught:
        await callproc.open_phone(fp.ringer_settings(settings))
    assert caught.value.reason == "internal_error" and LEAK not in repr(caught.value)
    assert client.log[-1] == "disconnect"


async def test_a_start_failure_disconnects_the_client(settings, monkeypatch, calls_cls):
    client = fp.FakeClient()
    use_client(monkeypatch, client)
    monkeypatch.setattr(calls_cls, "start", _failing_start)
    with pytest.raises(CallFailed) as caught:
        await callproc.open_phone(fp.ringer_settings(settings))
    assert caught.value.reason == "internal_error" and LEAK not in repr(caught.value)
    assert client.log[-1] == "disconnect"


async def _failing_start(self):
    raise RuntimeError(LEAK)


async def test_open_phone_never_calls_client_start(settings, monkeypatch, calls_cls):
    # Telethon's start() prompts for a phone number on standard input, which is the protocol pipe
    client = fp.FakeClient()
    use_client(monkeypatch, client)
    phone = await callproc.open_phone(fp.ringer_settings(settings))  # FakeClient.start raises if called
    assert isinstance(phone, TelegramPhone)
    assert client.connected  # and the phone is left open for the call


async def test_nothing_is_logged_at_info_by_the_libraries_loggers(settings, monkeypatch, calls_cls, caplog):
    use_client(monkeypatch, fp.FakeClient())
    with caplog.at_level(logging.DEBUG):
        await callproc.open_phone(fp.ringer_settings(settings))
        logging.getLogger("pytgcalls").info("owner access hash %s", fp.ACCESS)
        logging.getLogger("telethon").warning("owner access hash %s", fp.ACCESS)
    assert str(fp.ACCESS) not in caplog.text


# --- a call from the owner ---


def requested(who):
    call = tl.PhoneCallRequested(
        id=9, access_hash=8, date=None, admin_id=who, participant_id=1, g_a_hash=b"", protocol=None
    )
    return tl.UpdatePhoneCall(call)


async def test_only_a_call_from_the_owner_is_taken(calls_cls):
    phone, calls, client = make_phone(calls_cls)
    waiting = asyncio.ensure_future(phone.incoming())
    await asyncio.sleep(0)
    flt, taken = calls.handlers[2]
    assert flt == ("chat_update", fp.ChatUpdate.Status.INCOMING_CALL)
    ((received, event),) = client.raw
    assert event.types is tl.UpdatePhoneCall

    await received(requested(fp.OWNER_ID + 1))
    await taken(None, fp.ChatUpdate(fp.OWNER_ID + 1, fp.ChatUpdate.Status.INCOMING_CALL))
    await asyncio.sleep(0.05)  # long enough for a wrong one to be taken
    assert not waiting.done() and client.asked == []  # a stranger learns nothing, not even that it rings

    await received(requested(fp.OWNER_ID))
    await taken(None, fp.ChatUpdate(fp.OWNER_ID, fp.ChatUpdate.Status.INCOMING_CALL))
    await asyncio.wait_for(waiting, 1)
    ((peer, name),) = [(r.peer, type(r).__name__) for r in client.asked]
    assert (peer.id, peer.access_hash, name) == (9, 8, "ReceivedCallRequest")


async def test_a_child_that_picks_up_can_never_place_a_call(calls_cls):
    # play() would call the owner when they hung up a moment before it
    phone, calls, _ = make_phone(calls_cls)
    waiting = asyncio.ensure_future(phone.incoming())
    await asyncio.sleep(0)
    with pytest.raises(RuntimeError):
        await calls._app.request_call(fp.OWNER_ID, b"", None, False)
    waiting.cancel()
    calls._app = SimpleNamespace()  # another version of the library: better no answer than a surprise call
    with pytest.raises(CallFailed):
        await phone.incoming()


async def test_a_lost_connection_ends_the_wait(calls_cls):
    phone, _, client = make_phone(calls_cls)
    waiting = asyncio.ensure_future(phone.incoming())
    await asyncio.sleep(0)
    client.disconnected.set_result(None)
    with pytest.raises(CallFailed) as caught:
        await asyncio.wait_for(waiting, 1)
    assert caught.value.reason == "internal_error"
