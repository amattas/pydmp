"""Frame-accurate transport (docs/protocol.md "Framing"): one request on the wire, one frame back."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import DMPConnectionError, DMPInvalidResponseError, DMPTimeoutError
from pydmp.session.transport import Transport
from pydmp.transport import DMPTransport
from pydmp.wire.framing import MAX_FRAME_BYTES, encode_request

from .fakes import FakeWriter, as_stream_writer

if TYPE_CHECKING:
    from pydmp.session.transport import ConnectionFactory
    from pydmp.testing import FakePanel

    from .bench import PanelTarget

LOGIN = b"@    1!V2ABCD1234\r"
H = b"@    1!H\r"


@pytest.mark.bench
@pytest.mark.parametrize(
    ("panel_target", "shim"),
    [pytest.param({"nul": True}, True, id="nul-on"), pytest.param({"nul": False}, False, id="nul-off")],
    indirect=["panel_target"],
)
async def test_exchange_round_trip(panel_target: PanelTarget, shim: bool) -> None:  # noqa: FBT001
    # Framing/Reply: one request, exactly one frame back; the trailing NUL is not part of it.
    header = b"@ " + str(int(panel_target.account)).rjust(5).encode()
    transport = DMPTransport(panel_target.host, panel_target.port, timeout=2.0)
    send = transport.send_and_receive if shim else transport.exchange

    def framed(frame: bytes) -> bytes:
        return b"\x02" + frame + b"\r" if shim else frame

    await transport.connect()
    try:
        login = await send(encode_request(panel_target.account, "!V2" + panel_target.key.ljust(8)))
        assert login.startswith((framed(header + b"+V0")[:-1], framed(header + b"+V1")[:-1]))
        for _ in range(2):
            assert await send(encode_request(panel_target.account, "!H")) == framed(header + b"*H")
        assert await send(encode_request(panel_target.account, "!V0")) == framed(header + b"+V")
    finally:
        await transport.disconnect()


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("control", "expected"),
    [
        pytest.param("hold", DMPTimeoutError, id="hold"),
        pytest.param("drop", DMPConnectionError, id="drop"),
        pytest.param("oversize", DMPInvalidResponseError, id="oversize"),
    ],
)
async def test_exchange_failures(fake_panel: FakePanel, control: str, expected: type[Exception]) -> None:
    # Fail closed: the socket is closed before raising, so a late reply is never read as the next answer.
    transport = Transport(fake_panel.host, fake_panel.port, timeout=0.2)
    await transport.connect()
    await transport.exchange(LOGIN)
    if control == "oversize":
        fake_panel.script("!H", "*" + "X" * MAX_FRAME_BYTES)
    else:
        getattr(fake_panel, control)()
    # The hold row goes through the public shim: before this PR it returned b"" on silence.
    send = transport.send_and_receive if control == "hold" else transport.exchange
    with pytest.raises(expected) as exc_info:
        await send(H)
    assert exc_info.type is expected
    assert not transport.is_connected


async def test_transport_send_without_connect_raises() -> None:
    t = Transport("example", 1234, timeout=1.0)
    with pytest.raises(DMPConnectionError):
        await t.exchange(b"PING")


async def _hang(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    del host, port
    await asyncio.sleep(10)
    raise AssertionError("not reached")


async def _refuse(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    del host, port
    raise OSError("no route")


@pytest.mark.parametrize(
    ("factory", "expected"),
    [pytest.param(_hang, DMPTimeoutError, id="hangs"), pytest.param(_refuse, DMPConnectionError, id="oserror")],
)
async def test_transport_connect_failures(factory: ConnectionFactory, expected: type[Exception]) -> None:
    transport = Transport("h", 1, timeout=0.05, connection_factory=factory)
    with pytest.raises(expected) as exc_info:
        await transport.connect()
    assert exc_info.type is expected
    assert not transport.is_connected


class _SplitReader(asyncio.StreamReader):
    """Delivers a reply in fixed TCP reads: the next piece is fed only after the transport reads."""

    def __init__(self, pieces: list[bytes]) -> None:
        super().__init__()
        self._rest = pieces[1:]
        self.feed_data(pieces[0])

    async def read(self, n: int = -1) -> bytes:
        chunk = await super().read(n)
        if self._rest:
            self.feed_data(self._rest.pop(0))
        return chunk


P_REPLY = b"\x02@     1*P=00011A2B3C4D5E6F0A1B2C000000000000010125----YNN000000ALICE\x1e----\r\x00"


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("pieces", "secret", "marker"),
    [
        pytest.param(None, "ABCD1234", "!V2<redacted>", id="login key"),
        pytest.param([P_REPLY[:20], P_REPLY[20:]], "1A2B3C4D5E6F", "*P=<redacted>", id="split inside the code"),
        pytest.param([P_REPLY[:9], P_REPLY[9:]], "1A2B3C4D5E6F", "*P=<redacted>", id="split inside the marker"),
    ],
)
async def test_transport_debug_log_redacts(
    fake_panel: FakePanel,
    caplog: pytest.LogCaptureFixture,
    *,
    pieces: list[bytes] | None,
    secret: str,
    marker: str,
) -> None:
    # Frames are logged whole and redacted; raw chunks never are, so a secret split across reads cannot leak.
    async def split(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        del host, port
        assert pieces is not None
        return _SplitReader(pieces), as_stream_writer(FakeWriter())

    factory = None if pieces is None else split
    transport = Transport(fake_panel.host, fake_panel.port, timeout=1.0, connection_factory=factory)
    await transport.connect()
    with caplog.at_level(logging.DEBUG, logger="pydmp"):
        if pieces is None:
            await transport.exchange(LOGIN)
            await transport.exchange(H)
            assert "<<< '@     1*H' (nul=True)" in caplog.text
        else:
            await transport.exchange(b"@    1?P=0001\r")
    await transport.disconnect()
    assert secret not in caplog.text
    assert marker in caplog.text
