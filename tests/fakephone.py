"""Stand-ins for pytgcalls, ntgcalls and the Telethon client, so that open_phone and TelegramPhone can be
built and driven offline. Nothing here touches the network, Telegram or a sound device. The calls extra is
not installed when the tests run, so these modules are put into sys.modules for one test."""

import asyncio
import enum
import sys
import types
from types import SimpleNamespace

from pydantic import SecretStr
from telethon.events import Raw
from telethon.tl import types as tl
from telethon.tl.functions.phone import ReceivedCallRequest

from ahmad.core.callproc import CallFailed

API_ID = 8675309
API_HASH = "fake-api-hash-for-tests"
SESSION = "1fake-session-string-never-used"
ACCESS = -4815162342
OWNER_ID = 777000111


class CallBusy(Exception):
    pass


class CallDeclined(Exception):
    pass


class TimedOutAnswer(Exception):
    pass


class TelegramServerError(Exception):
    pass


class NotInCallError(Exception):
    pass


class FakePhone:
    """A callproc.Phone that talks to nobody. `fail` is the reason code that
    dial() raises. The owner is played by the test: owner_says() puts audio in `heard`, owner_hangs_up() sets
    `hung_up`."""

    def __init__(self, fail: str | None = None) -> None:
        self.heard: asyncio.Queue[bytes] = asyncio.Queue()
        self.hung_up = asyncio.Event()
        self.fail = fail
        self.sent: list[bytes] = []
        self.calls: list[str] = []  # "dial", "hang_up" and "close", in the order they happened
        self.asked = asyncio.Event()

    async def incoming(self) -> None:
        await self.asked.wait()

    async def dial(self) -> None:
        self.calls.append("dial")
        if self.fail:
            raise CallFailed(self.fail)

    async def send(self, pcm: bytes) -> None:
        self.sent.append(pcm)

    async def hang_up(self) -> None:
        self.calls.append("hang_up")

    async def close(self) -> None:
        self.calls.append("close")

    def owner_says(self, pcm: bytes) -> None:
        self.heard.put_nowait(pcm)

    def owner_calls(self) -> None:
        self.asked.set()

    def owner_hangs_up(self) -> None:
        self.hung_up.set()


class FakeSession:
    def __init__(self, log):
        self.log = log
        self.entities = []

    def process_entities(self, arg):
        self.log.append("seed")
        self.entities.append(arg)


class FakeClient:
    """What ringer.client(s, listen=True) returns in these tests."""

    def __init__(self, *, authorized=True, connect_error=None):
        self.log: list = []
        self.authorized = authorized
        self.connect_error = connect_error
        self.session = FakeSession(self.log)
        self.connected = False
        self.raw: list = []  # the handlers of add_event_handler, with their filter
        self.asked: list = []  # the requests made of Telegram
        self.disconnected = asyncio.get_running_loop().create_future()

    def add_event_handler(self, fn, event):
        self.raw.append((fn, event))

    async def __call__(self, request):
        self.asked.append(request)

    async def connect(self):
        self.log.append("connect")
        if self.connect_error:
            raise self.connect_error
        self.connected = True

    async def is_user_authorized(self):
        self.log.append("authorized?")
        return self.authorized

    async def disconnect(self):
        self.log.append("disconnect")
        self.connected = False

    async def start(self, *a, **k):  # Telethon's start() prompts on stdin: it must never be called
        raise AssertionError("client.start() would prompt for a phone number")


class PyTgCallsSession:
    notice_displayed = False


class FakeCalls:
    """The PyTgCalls stand-in. `instances` collects every one that open_phone builds."""

    instances: list = []

    def __init__(self, client):
        self.client = client
        self.handlers: list = []  # (filter, function)
        self.log: list = []
        self.play_error: Exception | None = None
        self.record_error: Exception | None = None
        self.send_error: Exception | None = None
        self.start_error: Exception | None = None
        self.played: list = []
        self._app = SimpleNamespace(request_call="the real one")
        self.recorded: list = []
        self.frames: list = []
        self.notice_at_construction = PyTgCallsSession.notice_displayed
        client.log.append("PyTgCalls()")
        FakeCalls.instances.append(self)

    def on_update(self, flt=None):
        def decorator(fn):
            self.handlers.append((flt, fn))
            return fn

        return decorator

    async def start(self):
        self.log.append("start")
        self.client.log.append(("start", PyTgCallsSession.notice_displayed))
        if self.start_error:
            raise self.start_error

    async def play(self, chat_id, stream=None, config=None):
        self.log.append("play")
        self.played.append((chat_id, stream, config))
        if self.play_error:
            raise self.play_error

    async def record(self, chat_id, stream=None, config=None):
        self.log.append("record")
        self.recorded.append((chat_id, stream, config))
        if self.record_error:
            raise self.record_error

    async def send_frame(self, chat_id, device, data, frame_data=None):
        if self.send_error:
            raise self.send_error
        self.frames.append((chat_id, device, data))

    async def leave_call(self, chat_id, close=False):
        self.log.append("leave_call")
        raise NotInCallError()  # the owner hung up first: hang_up() must swallow this


class _Status(enum.Flag):
    DISCARDED_CALL = enum.auto()
    BUSY_CALL = enum.auto()
    INCOMING_CALL = enum.auto()


class ChatUpdate:
    Status = _Status

    def __init__(self, chat_id, status):
        self.chat_id, self.status = chat_id, status


class StreamFrames:
    def __init__(self, chat_id, frames):
        self.chat_id, self.frames = chat_id, frames


class Direction(enum.Flag):
    OUTGOING = enum.auto()
    INCOMING = enum.auto()


class Device(enum.Flag):
    MICROPHONE = enum.auto()
    SPEAKER = enum.auto()


class ExternalMedia(enum.Enum):
    AUDIO = 1


class MediaStream:
    class Flags(enum.Enum):
        IGNORE = 1
        AUTO_DETECT = 2

    def __init__(self, media_path, audio_parameters=None, video_flags=None):
        self.media_path, self.audio_parameters, self.video_flags = media_path, audio_parameters, video_flags


class RecordStream:
    def __init__(self, audio=False, audio_parameters=None):
        self.audio, self.audio_parameters = audio, audio_parameters


class CallConfig:
    def __init__(self, timeout=60):
        self.timeout = timeout


class AudioParameters:
    def __init__(self, bitrate=48000, channels=1):
        self.bitrate, self.channels = bitrate, channels


def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__path__ = []  # a package, so that submodules import
    mod.__dict__.update(attrs)
    return mod


def lib():
    """The names open_phone hands to TelegramPhone, as a namespace (for building a TelegramPhone directly)."""
    return SimpleNamespace(
        filters=SimpleNamespace(
            stream_frame=lambda *a: ("stream_frame", *a), chat_update=lambda *a: ("chat_update", *a)
        ),
        Direction=Direction,
        ChatUpdate=ChatUpdate,
        Device=Device,
        ExternalMedia=ExternalMedia,
        MediaStream=MediaStream,
        RecordStream=RecordStream,
        CallConfig=CallConfig,
        AudioParameters=AudioParameters,
        CallBusy=CallBusy,
        CallDeclined=CallDeclined,
        TimedOutAnswer=TimedOutAnswer,
        TelegramServerError=TelegramServerError,
        Raw=Raw,
        UpdatePhoneCall=tl.UpdatePhoneCall,
        PhoneCallRequested=tl.PhoneCallRequested,
        InputPhoneCall=tl.InputPhoneCall,
        ReceivedCallRequest=ReceivedCallRequest,
    )


def install(monkeypatch):
    """Put the stand-in modules in sys.modules for this test. Returns the FakeCalls class."""
    PyTgCallsSession.notice_displayed = False
    FakeCalls.instances = []
    filters = _module(
        "pytgcalls.filters",
        stream_frame=lambda *a: ("stream_frame", *a),
        chat_update=lambda *a: ("chat_update", *a),
    )
    mods = {
        "ntgcalls": _module("ntgcalls", TelegramServerError=TelegramServerError),
        "pytgcalls": _module("pytgcalls", PyTgCalls=FakeCalls, filters=filters),
        "pytgcalls.filters": filters,
        "pytgcalls.exceptions": _module(
            "pytgcalls.exceptions",
            CallBusy=CallBusy,
            CallDeclined=CallDeclined,
            TimedOutAnswer=TimedOutAnswer,
            NotInCallError=NotInCallError,
        ),
        "pytgcalls.pytgcalls_session": _module(
            "pytgcalls.pytgcalls_session", PyTgCallsSession=PyTgCallsSession
        ),
        "pytgcalls.types": _module(
            "pytgcalls.types",
            CallConfig=CallConfig,
            ChatUpdate=ChatUpdate,
            Device=Device,
            Direction=Direction,
            ExternalMedia=ExternalMedia,
            MediaStream=MediaStream,
            RecordStream=RecordStream,
            StreamFrames=StreamFrames,
        ),
        "pytgcalls.types.raw": _module("pytgcalls.types.raw", AudioParameters=AudioParameters),
    }
    for name, mod in mods.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return FakeCalls


def ringer_settings(settings):
    """The test settings with every ringer value filled in."""
    return settings.model_copy(
        update={
            "telegram_ringer_api_id": API_ID,
            "telegram_ringer_api_hash": SecretStr(API_HASH),
            "telegram_ringer_session": SecretStr(SESSION),
            "telegram_ringer_owner_access": ACCESS,
            "telegram_owner_chat_id": str(OWNER_ID),
        }
    )


async def settle():
    """Let the handlers and tasks of the test loop run once."""
    await asyncio.sleep(0)
