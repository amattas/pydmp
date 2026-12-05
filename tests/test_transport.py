import asyncio
import logging
from typing import cast

import pytest

from pydmp.exceptions import DMPConnectionError, DMPTimeoutError
from pydmp.testing import FakePanel
from pydmp.transport import DMPTransport


class _FakeReader(asyncio.StreamReader):
    def __init__(self, chunks: list[bytes]) -> None:
        super().__init__()
        self._chunks = list(chunks)

    async def read(self, n: int) -> bytes:  # type: ignore[override]
        await asyncio.sleep(0)
        if not self._chunks:
            return b""
        return self._chunks.pop(0)


class _FakeWriter:
    def __init__(self) -> None:
        self.buffer = bytearray()
        self._closed = False

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def is_closing(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True

    async def wait_closed(self) -> None:
        await asyncio.sleep(0)

    def get_extra_info(self, name: str) -> object:  # for symmetry with real writer
        del name
        return None


async def test_transport_connect_send_receive(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_open_connection(host: str, port: int) -> tuple[_FakeReader, _FakeWriter]:
        del host, port
        return _FakeReader([b"part1", b"part2", b"\r", b""]), _FakeWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)

    t = DMPTransport("example", 1234, timeout=1.0)
    await t.connect()
    assert t.is_connected

    data = await t.send_and_receive(b"PING")
    # All chunks concatenated
    assert data.startswith(b"part1part2")

    await t.disconnect()
    assert not t.is_connected


async def test_transport_send_without_connect_raises() -> None:
    t = DMPTransport("example", 1234, timeout=1.0)
    with pytest.raises(DMPConnectionError):
        await t.send_and_receive(b"PING")


async def test_send_raw_redacts_remote_key(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    async def fake_open_connection(host: str, port: int) -> tuple[_FakeReader, _FakeWriter]:
        del host, port
        return _FakeReader([b""]), _FakeWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)

    t = DMPTransport("example", 1234, timeout=1.0)
    await t.connect()
    with caplog.at_level(logging.DEBUG, logger="pydmp.transport"):
        await t._send_raw(b"@    1!V2S3CRETKEY\r")
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "S3CRETKEY" not in logged
    assert "!V2<redacted>" in logged
    # Non-sensitive frames still log their content.
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="pydmp.transport"):
        await t._send_raw(b"@    1!S\r")
    assert "!S" in " ".join(r.getMessage() for r in caplog.records)
    await t.disconnect()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(TimeoutError(), DMPTimeoutError, id="timeout"),
        pytest.param(OSError("no route"), DMPConnectionError, id="oserror"),
    ],
)
async def test_transport_connect_errors(
    monkeypatch: pytest.MonkeyPatch, error: Exception, expected: type[DMPConnectionError]
) -> None:
    async def fail(host: str, port: int) -> None:
        del host, port
        raise error

    monkeypatch.setattr(asyncio, "open_connection", fail)
    t = DMPTransport("h", 1, timeout=0.01)
    with pytest.raises(expected):
        await t.connect()


class _R:
    async def read(self, n: int) -> bytes:
        del n
        # Simulate a long read that times out quickly inside this coroutine
        await asyncio.wait_for(asyncio.sleep(10), timeout=0.01)
        return b"data"


async def test_receive_timeout_breaks_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    t = DMPTransport("h", 1, timeout=0.01)
    # Install reader directly; no need to connect
    t._reader = cast(asyncio.StreamReader, _R())
    # Speed up rate limiting sleep
    import pydmp.transport as tr

    monkeypatch.setattr(tr, "RATE_LIMIT_SECONDS", 0)
    data = await t._receive()
    assert data == b""


LOGIN = b"@    1!V2ABCD1234\r"
H = b"@    1!H\r"


@pytest.mark.bench
@pytest.mark.parametrize("fake_panel", [pytest.param({"nul": True}, id="nul-on")], indirect=True)
async def test_exchange_round_trip(fake_panel: FakePanel) -> None:
    # Framing/Reply: one request, exactly one frame back; the trailing NUL is not part of it.
    transport = DMPTransport(fake_panel.host, fake_panel.port, timeout=1.0)
    await transport.connect()
    try:
        assert (await transport.send_and_receive(LOGIN)).startswith((b"\x02@     1+V0", b"\x02@     1+V1"))
        for _ in range(2):
            assert await transport.send_and_receive(H) == b"\x02@     1*H\r"
        assert await transport.send_and_receive(b"@    1!V0\r") == b"\x02@     1+V\r"
    finally:
        await transport.disconnect()


@pytest.mark.parametrize(("control", "expected"), [pytest.param("hold", DMPTimeoutError, id="hold")])
async def test_exchange_failures(fake_panel: FakePanel, control: str, expected: type[Exception]) -> None:
    transport = DMPTransport(fake_panel.host, fake_panel.port, timeout=0.2)
    await transport.connect()
    await transport.send_and_receive(LOGIN)
    getattr(fake_panel, control)()
    with pytest.raises(expected) as exc_info:
        await transport.send_and_receive(H)
    assert exc_info.type is expected
    assert not transport.is_connected
