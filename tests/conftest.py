import asyncio
import getpass
import uuid

import pytest

from ahmad import brains as brains_module
from ahmad import laree
from ahmad.assistant import Assistant
from ahmad.brains import BrainError
from ahmad.core import callctl
from ahmad.core.config import Settings
from ahmad.core.store import get_state, open_store

FIND_CLAUDE = brains_module.find_claude


@pytest.fixture(autouse=True)
def _nobody_at_the_keyboard(monkeypatch):
    """Whoever uses this computer meanwhile must not change what a test sees."""
    monkeypatch.setattr("ahmad.core.win32.idle", lambda: float("inf"))


@pytest.fixture(autouse=True)
def no_real_claude(monkeypatch):
    """No test may start the real claude.exe. Tests that run a stand-in replace Claude.launcher."""
    monkeypatch.setattr(brains_module, "find_claude", lambda: None)


PHONE_TRUSTED = Assistant.phone_trusted


@pytest.fixture(autouse=True)
def limited_phone(monkeypatch):
    """Tests are about the stricter case, a phone the owner has limited, until they say otherwise: by setting
    "phone.limited" to "0", or with the fixture `trusted_phone` for how it is out of the box."""
    monkeypatch.setattr(Assistant, "phone_trusted", lambda a: get_state(a.conn, "phone.limited") == "0")


@pytest.fixture
def trusted_phone(limited_phone, monkeypatch):
    monkeypatch.setattr(Assistant, "phone_trusted", PHONE_TRUSTED)


@pytest.fixture(autouse=True)
def no_real_github(monkeypatch):
    """No test asks GitHub or Laree's sites anything. Tests of laree.py give it a transport of their own."""

    async def quiet(self):
        return "", [], []

    monkeypatch.setattr(laree.Laree, "look", quiet)


@pytest.fixture(autouse=True)
def no_failed_calls_remembered(monkeypatch):
    """callctl keeps the count of failed calls in the process (spec section 10). A test neither starts with a
    count left by another test nor leaves one behind: monkeypatch puts the old values back at the end."""
    monkeypatch.setattr(callctl, "_streak", 0)
    monkeypatch.setattr(callctl, "_last_failure", 0.0)


async def until(check, timeout=5):
    """Wait for something to happen, instead of guessing how long a busy machine needs for it."""
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.005)


class FakeBrain:
    def __init__(self, reply="fine", fail=False, hang=False):
        self.reply, self.fail, self.hang = reply, fail, hang
        self.calls = 0
        self.seen: list[list[dict]] = []  # the messages of every call

    async def ask(self, system, messages, heard=None):
        self.calls += 1
        self.seen.append(messages)
        if self.hang:
            await asyncio.Event().wait()
        if self.fail:
            raise BrainError("down")
        return self.reply


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,  # never read the real ahmad.env
        ahmad_home=tmp_path / "home",
        ahmad_pipe=rf"\\.\pipe\ahmad-test-{uuid.uuid4().hex}",
        ahmad_hands_pipe=rf"\\.\pipe\ahmad-test-hands-{uuid.uuid4().hex}",  # never the real hands
        ahmad_work=tmp_path,
        ahmad_owner=getpass.getuser(),
        nvidia_api_key="nvapi-SECRET-test-value",
    )


@pytest.fixture
def conn(settings):
    c = open_store(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def brains():
    return {
        "claude": FakeBrain("from claude"),
        "nim": FakeBrain("from nim"),
        "haiku": FakeBrain("from haiku"),
    }
