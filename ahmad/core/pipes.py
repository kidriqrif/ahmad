"""The named pipe between core and its frontends: asyncio streams, with an explicit list of who may open the
pipe, and both ends identified by Windows rather than by what they say."""

from __future__ import annotations

import asyncio
import os
from asyncio import windows_events, windows_utils
from collections.abc import Awaitable, Callable

from ahmad.core import win32

CORE_PIPE = r"\\.\pipe\ahmad-core"
HANDS_PIPE = r"\\.\pipe\ahmad-hands"
OnClient = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


class PipeTaken(OSError):
    """Someone already holds the pipe's name: another core, or something posing as one."""


class _GuardedPipeServer(windows_events.PipeServer):
    """asyncio's pipe server, with our security descriptor on every instance. It makes instances through
    this one private method; the rest is stdlib. Tied to CPython 3.12, which pyproject pins."""

    def __init__(self, address: str, sddl: str):
        self._sddl = sddl
        super().__init__(address)

    def _server_pipe_handle(self, first: bool):
        if self.closed():
            return None
        pipe = windows_utils.PipeHandle(win32.create_pipe(self._address, self._sddl, first))
        self._free_instances.add(pipe)
        return pipe


class Listener:
    def __init__(self, server):
        self.server = server

    def close(self) -> None:
        self.server.close()

    async def serve_forever(self) -> None:
        await asyncio.Event().wait()  # connections arrive on the loop by themselves

    async def __aenter__(self) -> Listener:
        return self

    async def __aexit__(self, *exc) -> None:
        self.close()


async def serve(address: str, on_client: OnClient, *, allow: str, limit: int) -> Listener:
    """Listen on a pipe that only this account, the account `allow` (a SID) and SYSTEM can open."""
    me = win32.current_sid()
    sddl = f"O:{me}D:P(A;;GA;;;{win32.SYSTEM})(A;;GA;;;{me})(A;;GRGW;;;{allow})"

    def protocol() -> asyncio.StreamReaderProtocol:
        return asyncio.StreamReaderProtocol(asyncio.StreamReader(limit=limit), on_client)

    stock = windows_events.PipeServer
    # start_serving_pipe names the class itself. It never suspends before creating it, so nothing else on
    # this loop can see the swap.
    windows_events.PipeServer = lambda a: _GuardedPipeServer(a, sddl)
    try:
        [server] = await asyncio.get_running_loop().start_serving_pipe(protocol, address)
    except PermissionError as e:
        raise PipeTaken(f"{address} is already held by another process") from e
    finally:
        windows_events.PipeServer = stock
    return Listener(server)


def core_accounts() -> set[str]:
    """Who a frontend accepts as core: the core account (AHMAD_CORE_USER), or itself when core is run by
    hand during development."""
    named = win32.account_sid(os.environ.get("AHMAD_CORE_USER", "ahmad"))
    return {win32.current_sid()} | ({named} if named else set())


async def connect(
    address: str, *, limit: int, trusted: set[str] | None = None
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open a pipe, and check who made it before a word is sent: any program can claim a free pipe name."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=limit)
    protocol = asyncio.StreamReaderProtocol(reader)
    transport, _ = await loop.create_pipe_connection(lambda: protocol, address)
    writer = asyncio.StreamWriter(transport, protocol, reader, loop)
    if win32.handle_owner(handle(writer)) not in (core_accounts() if trusted is None else trusted):
        writer.close()
        raise ConnectionError(f"{address} was not made by Ahmad's core account")
    return reader, writer


def handle(writer: asyncio.StreamWriter) -> int:
    return writer.get_extra_info("pipe").fileno()


def peer_sid(writer: asyncio.StreamWriter) -> str:
    """The account connected to us. Call only after a line has been read from it."""
    return win32.client_sid(handle(writer))
