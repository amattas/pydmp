"""Frame-accurate transport (docs/protocol.md "Framing"): one request on the wire, one frame back."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import (
    DMPConnectionError,
    DMPInvalidResponseError,
    DMPTimeoutError,
)
from pydmp.session.session import Session
from pydmp.session.transport import IntervalPacer, Transport
from pydmp.wire import registry
from pydmp.wire.framing import MAX_FRAME_BYTES, encode_request
from pydmp.wire.replies import KeepAlive

from .fakes import FakeWriter, as_stream_writer

if TYPE_CHECKING:
    from pydmp.session.transport import ConnectionFactory
    from pydmp.testing import FakePanel

    from .bench import PanelTarget

LOGIN = b"@    1!V2ABCD1234\r"
H = b"@    1!H\r"


async def _round_trip(transport: Transport, frame: bytes) -> bytes:
    """Send one frame and read the next (the session's pump is the only reader in pydmp itself)."""
    await transport.send(frame)
    return await transport.read_frame()


@pytest.mark.bench
@pytest.mark.parametrize(
    "panel_target",
    [
        pytest.param({"nul": True}, id="nul-on"),
        pytest.param({"nul": False}, id="nul-off"),
    ],
    indirect=True,
)
async def test_exchange_round_trip(panel_target: PanelTarget) -> None:
    # Framing/Reply: one request, exactly one frame back; the trailing NUL is not part of it.
    header = b"@ " + str(int(panel_target.account)).rjust(5).encode()
    transport = Transport(panel_target.host, panel_target.port, timeout=2.0)
    await transport.connect()

    async def exchange(body: str) -> bytes:
        return await _round_trip(transport, encode_request(panel_target.account, body))

    try:
        login = await exchange("!V2" + panel_target.key.ljust(8))
        assert login.startswith((header + b"+V0", header + b"+V1"))
        for _ in range(2):
            assert await exchange("!H") == header + b"*H"
        assert await exchange("!V0") == header + b"+V"
    finally:
        await transport.disconnect()


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("control", "expected"),
    [
        pytest.param("drop", DMPConnectionError, id="drop"),
        pytest.param(
            "eof", DMPConnectionError, id="Framing: the panel closed the socket (EOF)"
        ),
        pytest.param("oversize", DMPInvalidResponseError, id="oversize"),
        pytest.param(
            "expire_session",
            b"@     1+V",
            id="Framing/Session [bench] open items 1-2: an unsolicited +V is read as a frame, socket stays open",
        ),
        pytest.param("never-connected", DMPConnectionError, id="never connected"),
    ],
)
async def test_exchange_failures(
    fake_panel: FakePanel, *, control: str, expected: type[Exception] | bytes
) -> None:
    # Fail closed: a failed send or read closes the socket before raising, so a late reply is never read.
    factory = _eof_after_login if control == "eof" else None
    transport = Transport(
        fake_panel.host, fake_panel.port, timeout=0.2, connection_factory=factory
    )
    if control != "never-connected":
        await transport.connect()
        await _round_trip(transport, LOGIN)
    if control == "oversize":
        fake_panel.script("!H", "*" + "X" * MAX_FRAME_BYTES)
    elif control in {"drop", "expire_session"}:
        getattr(fake_panel, control)()
    if isinstance(expected, bytes):
        assert await transport.read_frame() == expected
    else:
        with pytest.raises(expected) as exc_info:
            await _round_trip(transport, H)
        assert exc_info.type is expected
    assert transport.is_connected is isinstance(expected, bytes)
    await transport.disconnect()


class _RecordingPacer:
    """Records how many requests the fake had received at each turn, then yields to other tasks."""

    def __init__(self, fake: FakePanel) -> None:
        self.fake = fake
        self.seen: list[int] = []

    async def wait_turn(self) -> None:
        self.seen.append(len(self.fake.requests))
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("script", "concurrent"),
    [
        pytest.param(
            ("!H", "*H", "+X"),
            False,
            id="Framing: a frame read with a reply never answers the next",
        ),
        pytest.param((), True, id="Framing: concurrent callers never pipeline"),
    ],
)
async def test_exchange_order(
    fake_panel: FakePanel, *, script: tuple[str, ...], concurrent: bool
) -> None:
    # The pacer runs once before each send, inside the session's wire lock; teardown asserts no pipelining.
    pacer = _RecordingPacer(fake_panel)
    session = Session(account=fake_panel.scenario.account, pacer=pacer)
    await session.open(fake_panel.host, fake_panel.port, timeout=1.0)
    await session.login(fake_panel.scenario.key)
    if script:
        fake_panel.script(*script)
    keep_alive = registry.KEEP_ALIVE.build()
    if concurrent:
        replies = list(
            await asyncio.gather(
                session.request(keep_alive), session.request(keep_alive)
            )
        )
    else:
        replies = [await session.request(keep_alive), await session.request(keep_alive)]
    assert replies == [KeepAlive(), KeepAlive()]
    await session.close()
    assert not session.is_connected
    assert pacer.seen == [0, 1, 2]


async def test_interval_pacer_spaces_turns() -> None:
    # The first turn is immediate; the next waits out the interval from the previous turn.
    loop = asyncio.get_running_loop()
    pacer = IntervalPacer(0.05)
    start = loop.time()
    await pacer.wait_turn()
    first = loop.time()
    await pacer.wait_turn()
    assert first - start < 0.05 <= loop.time() - first + 0.001


async def _eof_after_login(
    host: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    # Answers the login, then the panel closes its side: the next read returns b"".
    del host, port
    reader = asyncio.StreamReader()
    reader.feed_data(b"\x02@     1+V020000100001\r\x00")
    reader.feed_eof()
    return reader, as_stream_writer(FakeWriter())


async def _hang(
    host: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    del host, port
    await asyncio.sleep(10)
    raise AssertionError("not reached")


async def _refuse(
    host: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    del host, port
    raise OSError("no route")


@pytest.mark.parametrize(
    ("factory", "expected"),
    [
        pytest.param(_hang, DMPTimeoutError, id="hangs"),
        pytest.param(_refuse, DMPConnectionError, id="oserror"),
    ],
)
async def test_transport_connect_failures(
    factory: ConnectionFactory, expected: type[Exception]
) -> None:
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


P_BODY = "*P=00011A2B3C4D5E6F0A1B2C000000000000010125----YNN000000ALICE\x1e----"
P_REPLY = b"\x02@     1" + P_BODY.encode() + b"\r\x00"


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("pieces", "script", "secret", "marker"),
    [
        # Secret-bearing commands (and frames no request owns) log direction, root and length only.
        pytest.param(None, (), "ABCD1234", ">>> !V2 [", id="login key"),
        pytest.param(
            None,
            ("!H", "*H", P_BODY),
            "1A2B3C4D5E6F",
            "<<< dropped *P= [",
            id="frame dropped after the reply",
        ),
        # Exact records: a one-character leak of the secret would not fail a whole-secret substring check.
        pytest.param(
            None,
            ("!H", "*H", "*P=0001\r1A2B3C4D5E6F0A1B2C000000"),
            "1A2B3C4D5E6F",
            "<<< dropped <no root> [24 bytes, sensitive]",
            id="dropped tail of a row split by a CR",
        ),
        pytest.param(
            None,
            ("!H", "*H\r*ZZ12345678"),
            "12345678",
            "<<< dropped *ZZ [11 bytes, sensitive]",
            id="dropped header-less secret frame",
        ),
        pytest.param(
            [P_REPLY[:20], P_REPLY[20:]],
            (),
            "1A2B3C4D5E6F",
            "<<< *P= [",
            id="split inside the code",
        ),
        pytest.param(
            [P_REPLY[:9], P_REPLY[9:]],
            (),
            "1A2B3C4D5E6F",
            "<<< *P= [",
            id="split inside the marker",
        ),
    ],
)
async def test_transport_debug_log_redacts(
    fake_panel: FakePanel,
    caplog: pytest.LogCaptureFixture,
    *,
    pieces: list[bytes] | None,
    script: tuple[str, ...],
    secret: str,
    marker: str,
) -> None:
    # Frames are logged whole and redacted, by the session; raw chunks never are, so a secret split across
    # reads cannot leak.
    async def split(
        host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        del host, port
        assert pieces is not None
        return _SplitReader(pieces), as_stream_writer(FakeWriter())

    factory = None if pieces is None else split
    session = Session(account=fake_panel.scenario.account, connection_factory=factory)
    await session.open(fake_panel.host, fake_panel.port, timeout=1.0)
    with caplog.at_level(logging.DEBUG, logger="pydmp"):
        if pieces is None:
            await session.login(fake_panel.scenario.key)
            if script:
                fake_panel.script(*script)
            await session.request(registry.KEEP_ALIVE.build())
            assert ">>> '@    1!H\\r'" in caplog.text
            assert "<<< '@     1*H' (nul=True)" in caplog.text
            assert ("<<< dropped" in caplog.text) == bool(script)
        else:
            await session.request(registry.USER_CODES.build(user=1))
    await session.close()
    assert secret not in caplog.text
    assert marker in caplog.text
