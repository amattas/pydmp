"""Typed reusable test doubles for the pydmp test suite."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from pydmp.model.users import UserCode

if TYPE_CHECKING:
    from pydmp.panel import DMPPanel

ConfigFactory = Callable[..., Path]
CliPanel = Callable[[type[object]], None]

IDENTITY_READ: Final = (b"@    1? \r", b"@    1?ZX1\r")
"""What ``DMPPanel.connect()`` sends to account 1 after the ``!V2`` login: Version ``? ``, then Identity ``?ZX1``."""
CONNECT_FRAMES: Final = 1 + len(IDENTITY_READ)
"""Requests ``DMPPanel.connect()`` sends: the login and the identity read; a command's frames follow them."""


class FakeWriter:
    """Minimal async writer that records everything written to it."""

    def __init__(self) -> None:
        self.buffer = bytearray()
        self.closed = False

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def get_extra_info(self, name: str) -> object:
        del name
        return ("127.0.0.1", 0)

    def close(self) -> None:
        self.closed = True

    def is_closing(self) -> bool:
        return self.closed

    async def wait_closed(self) -> None:
        await asyncio.sleep(0)


class ManualClock:
    """A ``pydmp.session.keepalive.Clock`` whose time moves only when it is read or slept on.

    ``monotonic()`` advances ``step`` per call; ``sleep(d)`` records ``d``, advances by it and yields to the
    loop once, so keep-alive and backoff paths take milliseconds. With ``gated=True`` time does not step:
    ``sleep(d)`` records ``d``, then blocks until :meth:`advance` moves time to its deadline, or until
    cancelled (a reconnect stopped mid-backoff). With ``fail`` set, every later sleep raises it when awaited.
    """

    def __init__(self, *, step: float = 0.25, gated: bool = False) -> None:
        self.now = 0.0
        self.step = 0.0 if gated else step
        self.gated = gated
        self.sleeps: list[float] = []
        self.fail: Exception | None = None
        self._moved = asyncio.Event()

    def monotonic(self) -> float:
        self.now += self.step
        return self.now

    def advance(self, seconds: float) -> None:
        """Move time forward and wake every gated sleep whose deadline it reaches."""
        self.now += seconds
        moved, self._moved = self._moved, asyncio.Event()
        moved.set()

    def sleep(self, seconds: float) -> Coroutine[object, object, None]:
        # Not ``async def``: a gated deadline counts from the call, not from when the sleep task first runs.
        self.sleeps.append(seconds)
        if self.fail is not None:
            return self._raise(self.fail)
        return self._until(self.now + seconds) if self.gated else self._step(seconds)

    @staticmethod
    async def _raise(exc: Exception) -> None:
        raise exc

    async def _until(self, deadline: float) -> None:
        while self.now < deadline:
            await self._moved.wait()

    async def _step(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)


def as_stream_writer(fake: FakeWriter) -> asyncio.StreamWriter:
    """Cast a structurally compatible fake at a stream-writer boundary."""
    return cast("asyncio.StreamWriter", fake)


def wait_until(predicate: Callable[[], object], *, timeout: float = 5.0) -> None:
    """Block until ``predicate()`` is truthy; fail the test after ``timeout`` seconds."""
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, f"condition not met within {timeout} s"
        time.sleep(0.01)


def cast_panel(fake: object) -> DMPPanel:
    """Cast a structurally compatible test panel at an injection boundary."""
    return cast("DMPPanel", fake)


def make_user_code(
    code: str = "1234",
    pin: str = "",
    number: int = 1,
    name: str = "USER",
) -> UserCode:
    """Build a UserCode with sensible defaults."""
    return UserCode(
        number=number,
        code=code,
        pin=pin,
        profiles=(1, 2, 3, 4),
        expiration_date="010125",
        start_date=None,
        active=None,
        send_code_to_locks=None,
        temporary=None,
        name=name,
    )


class MinimalPanel:
    """Minimal no-op DMPPanel-compatible fake for CLI tests."""

    def __init__(self, port: int = 2011, timeout: float = 10.0, *, allow_hazardous: bool = False) -> None:
        self.port = port
        self.timeout = timeout
        self.allow_hazardous = allow_hazardous

    async def connect(self, host: str, account_number: str, remote_key: str) -> None:
        del host, account_number, remote_key

    async def disconnect(self) -> None:
        return None
