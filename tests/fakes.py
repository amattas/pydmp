"""Typed reusable test doubles for the pydmp test suite."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, cast

from pydmp.user import UserCode

if TYPE_CHECKING:
    from pydmp.panel import DMPPanel

ConfigFactory = Callable[..., Path]
CliPanel = Callable[[type[object]], None]


class FakeReader:
    """Minimal async reader that yields pre-chunked byte payloads."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, n: int = -1) -> bytes:
        del n
        if not self._chunks:
            return b""
        return self._chunks.pop(0)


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
    loop once, so keep-alive and backoff paths take milliseconds. With ``gated=True`` time does not step and
    ``sleep(d)`` records ``d``, then blocks until cancelled (a reconnect stopped mid-backoff).
    """

    def __init__(self, *, step: float = 0.25, gated: bool = False) -> None:
        self.now = 0.0
        self.step = 0.0 if gated else step
        self.gated = gated
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        self.now += self.step
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if self.gated:
            await asyncio.Event().wait()
        self.now += seconds
        await asyncio.sleep(0)


def as_stream_reader(fake: FakeReader) -> asyncio.StreamReader:
    """Cast a structurally compatible fake at a stream-reader boundary."""
    return cast("asyncio.StreamReader", fake)


def as_stream_writer(fake: FakeWriter) -> asyncio.StreamWriter:
    """Cast a structurally compatible fake at a stream-writer boundary."""
    return cast("asyncio.StreamWriter", fake)


def frame_with_header(account: bytes, z_body: bytes) -> bytes:
    """Build a real-panel-shaped S3 frame."""
    header = b"\x02\x00\x00\x00\x00\x00\x00"
    return header + account + z_body + b"\r"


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
    number: str = "0001",
    name: str = "USER",
) -> UserCode:
    """Build a UserCode with sensible defaults."""
    return UserCode(
        number=number,
        code=code,
        pin=pin,
        profiles=("001", "002", "003", "004"),
        temp_date="010125",
        exp_date="0900",
        name=name,
    )


class MinimalPanel:
    """Minimal no-op DMPPanel-compatible fake for CLI tests."""

    def __init__(self, port: int = 2011, timeout: float = 10.0) -> None:
        self.port = port
        self.timeout = timeout

    async def connect(self, host: str, account_number: str, remote_key: str) -> None:
        del host, account_number, remote_key

    async def disconnect(self) -> None:
        return None
