import asyncio
import getpass

import pytest

from ahmad.brains import BrainError
from ahmad.core.config import Settings
from ahmad.core.store import open_store


class FakeBrain:
    def __init__(self, reply="fine", fail=False, hang=False):
        self.reply, self.fail, self.hang = reply, fail, hang
        self.calls = 0
        self.seen: list[list[dict]] = []  # the messages of every call

    async def ask(self, system, messages):
        self.calls += 1
        self.seen.append(messages)
        if self.hang:
            await asyncio.Event().wait()
        if self.fail:
            raise BrainError("down")
        return self.reply


@pytest.fixture
def settings(tmp_path):
    (tmp_path / "ipc").mkdir()
    return Settings(
        _env_file=None,  # never read the real ~/.ahmad/ahmad.env
        ahmad_home=tmp_path / "home",
        ahmad_ipc_dir=tmp_path / "ipc",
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
        "local": FakeBrain("from local"),
    }
