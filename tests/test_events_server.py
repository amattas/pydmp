"""``DMPStatusServer`` over a real loopback socket, driven by ``pydmp.testing.S3Client``.

docs/protocol.md "Realtime events (Serial 3 / PC Log)": each frame is answered ACK ``STX <acct5> 0x06 CR``
or, on a bad CRC, NAK ``STX <acct5> 0x15 CR``; only valid event frames reach subscribers. Frames come from
the independent oracle ``testing.s3`` (its own CRC-16/ARC) or are byte literals.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from pydmp import DMPInvalidParameterError, DMPStatusServer, DMPStatusServerSync, ParsedEvent, S3Message
from pydmp.testing import S3Client
from pydmp.testing.crc import crc16_arc
from pydmp.testing.s3 import s3_body, s3_frame

from .fake_client import REFERENCE_S3_BODY, REFERENCE_S3_FRAME

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Sized

    from pydmp.model.types import Unsubscribe

ACK_1 = b"\x02    1\x06\r"
NAK_1 = b"\x02    1\x15\r"
ARMED = s3_body("Zq", 't "CL', 'u 00001"ADMIN', 'a 001"MAIN')
_NO_MINUTES_SPAN = b"      1 " + REFERENCE_S3_BODY.encode("latin-1")
NO_MINUTES_FRAME = b"\x02" + f"{crc16_arc(_NO_MINUTES_SPAN):04X}".encode("ascii") + _NO_MINUTES_SPAN + b"\r"
_LOGGER = "pydmp.events.server"

type Dispatched = tuple[str | None, str, int, bool]


def _zone(number: int) -> bytes:
    return s3_frame(s3_body("Za", 't "BU', f'z {number:03d}"Z{number}'))


@dataclass(frozen=True)
class FrameCase:
    """Bytes sent on one connection, the replies expected, what subscribers get and how the connection ends."""

    sends: tuple[tuple[bytes, tuple[int, ...]], ...]
    replies: tuple[bytes, ...] = ()
    dispatched: tuple[Dispatched, ...] = ()
    closed: bool = False
    warnings: int = 0
    max_connections: int = 8
    idle_timeout: float = 300.0
    other_connections: int = 0
    connections: int = 1  # the sends repeat on this many connections, one after the other


FRAME_CASES = {
    "space-padded-acct": FrameCase(((REFERENCE_S3_FRAME, ()),), (ACK_1,), (("Za", "1", 0, False),)),
    # LLL ("length from Z through CR") is read, not enforced [bench]: a wrong value still dispatches.
    "zero-padded-acct": FrameCase(
        ((s3_frame(ARMED.replace("\\039\\", "\\999\\"), account="00001"), ()),),
        (b"\x0200001\x06\r",),
        (("Zq", "00001", 0, False),),
    ),
    # Each NAK is sent, but only the first CRC mismatch is a WARNING (the rest DEBUG), across connections too:
    # a host reconnecting for every bad frame cannot flood the log.
    "bad-crc-nak": FrameCase(((s3_frame(ARMED, corrupt_crc=True) * 2, ()),), (NAK_1,) * 4, warnings=1, connections=2),
    "crc-lowercase-hex": FrameCase(((s3_frame(ARMED, lower_hex=True), ()),), (ACK_1,), (("Zq", "1", 0, False),)),
    # Only the first line that is not a frame is a WARNING (the rest DEBUG), across connections too.
    "no-stx": FrameCase(((s3_frame(ARMED)[1:] * 2, ()),), warnings=1, connections=2),
    # A valid frame (anyone can compute the CRC) does not re-arm the WARNING: one per kind per minute.
    "warning-not-rearmed-by-valid-frames": FrameCase(((s3_frame("za\\") + b"x\r", ()),) * 5, (ACK_1,) * 5, warnings=1),
    "too-short": FrameCase(((b"\x02F14D  1\r", ()),), warnings=1),
    # "acct5 right-justified, space-padded": "1    " (10000 by the Framing rule, not 1) is a malformed header.
    "left-justified-acct": FrameCase(((s3_frame(ARMED, account="1    "), ()),), warnings=1),
    # "Other event dialects": a little-z line (only its leading z is from the reference) is ACKed, not dispatched.
    "valid-non-event-line": FrameCase(((s3_frame("za\\"), ()),), (ACK_1,)),
    # Plan step 4, "&<min5> (or /<min5>)": a valid frame without the minutes field is ACKed, not dispatched.
    "no-minutes-field": FrameCase(((NO_MINUTES_FRAME, ()),), (ACK_1,)),
    "two-frames-one-chunk": FrameCase(
        ((s3_frame(ARMED) + REFERENCE_S3_FRAME, ()),), (ACK_1, ACK_1), (("Zq", "1", 0, False), ("Za", "1", 0, False))
    ),
    "split-across-chunks": FrameCase(((REFERENCE_S3_FRAME, (3, 9, 20)),), (ACK_1,), (("Za", "1", 0, False),)),
    # "&<min5> (or /<min5>): minutes since the event occurred": a retried event arrives late.
    "minutes-ago-replay-&": FrameCase(((s3_frame(ARMED, minutes_ago=125), ()),), (ACK_1,), (("Zq", "1", 125, True),)),
    "minutes-ago-live-/": FrameCase(((s3_frame(ARMED, sign="/"), ()),), (ACK_1,), (("Zq", "1", 0, False),)),
    # More than one read of junk: the listener closes with bytes unread (a reset, not a clean FIN).
    "over-long-line-closes": FrameCase(((b"\x02" + b"7" * 1_000_000, ()),), closed=True, warnings=1, connections=2),
    # A complete line over MAX_FRAME (its CR in a later read) is refused too, valid CRC or not: no ACK, no dispatch.
    "over-long-complete-line-closes": FrameCase(
        ((s3_frame("Za\\999\\z " + "1" * 4400 + "\\"), (1000,)),), closed=True, warnings=1
    ),
    "connection-cap": FrameCase(((b"", ()),), closed=True, warnings=1, max_connections=8, other_connections=8),
    "idle-timeout-closes": FrameCase(((REFERENCE_S3_FRAME[:20], ()),), closed=True, idle_timeout=0.2),
    # Lines that are not valid frames do not extend the idle deadline: the frame sent after it is not answered.
    "idle-timeout-junk-lines": FrameCase(
        ((b"\r", ()), (b"x\r", ()), (b"\r", ()), (REFERENCE_S3_FRAME, ())), closed=True, warnings=1, idle_timeout=0.25
    ),
}


@pytest.fixture
async def started() -> AsyncIterator[Callable[..., Awaitable[DMPStatusServer]]]:
    """Factory for servers on a free loopback port; every one is stopped at teardown."""
    servers: list[DMPStatusServer] = []

    async def start(*, queue_size: int = 256, max_connections: int = 8, idle_timeout: float = 300.0) -> DMPStatusServer:
        server = DMPStatusServer(
            "127.0.0.1", 0, queue_size=queue_size, max_connections=max_connections, idle_timeout=idle_timeout
        )
        await server.start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        await server.stop()


async def _settle(seen: Sized, count: int) -> None:
    """Wait until ``count`` events were dispatched, then a little longer for any extra one."""
    async with asyncio.timeout(2):
        while len(seen) < count:  # noqa: ASYNC110 - dispatch runs on the server's worker task
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)


@pytest.mark.parametrize("case", [pytest.param(case, id=case_id) for case_id, case in FRAME_CASES.items()])
async def test_frame_handling(
    started: Callable[..., Awaitable[DMPStatusServer]], caplog: pytest.LogCaptureFixture, case: FrameCase
) -> None:
    server = await started(max_connections=case.max_connections, idle_timeout=case.idle_timeout)
    seen: list[Dispatched] = []
    server.subscribe(lambda evt: seen.append((evt.category, evt.account, evt.minutes_ago, evt.is_replay)))
    others = [await asyncio.open_connection("127.0.0.1", server.port) for _ in range(case.other_connections)]
    await asyncio.sleep(0.05)
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    replies: list[bytes] = []
    try:
        for _ in range(case.connections):
            async with S3Client("127.0.0.1", server.port) as client:
                replies += [reply for data, chunks in case.sends for reply in await client.send(data, chunks=chunks)]
                await _settle(seen, len(case.dispatched))
                closed = (await client.wait_closed(2.0)) if case.closed else client.closed
    finally:
        for _, writer in others:
            writer.close()
    warnings = len([r for r in caplog.records if r.name == _LOGGER and r.levelno == logging.WARNING])
    assert (replies, seen, closed, warnings) == (list(case.replies), list(case.dispatched), case.closed, case.warnings)
    assert (server.last_event_at is not None) == bool(case.dispatched)


async def _raising_callback_isolated(
    server: DMPStatusServer, client: S3Client, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[ParsedEvent] = []
    # A CancelledError raised by a callback (one awaiting something another task cancelled) is its failure
    # too: the worker survives it and later events are still delivered.
    errors = iter([RuntimeError("boom"), asyncio.CancelledError()])

    def bad(_: ParsedEvent) -> None:
        raise next(errors)

    server.subscribe(bad)
    server.subscribe(seen.append)
    assert [await client.send(REFERENCE_S3_FRAME) for _ in range(2)] == [[ACK_1], [ACK_1]]
    await _settle(seen, 2)
    records = [r for r in caplog.records if r.name == _LOGGER and r.levelno >= logging.ERROR]
    assert [type(r.exc_info[1]) for r in records if r.exc_info] == [RuntimeError, asyncio.CancelledError]


async def _unsubscribe_stops_delivery(server: DMPStatusServer, client: S3Client, _: pytest.LogCaptureFixture) -> None:
    seen: list[ParsedEvent] = []
    unsubscribe: Unsubscribe = server.subscribe(seen.append)
    await client.send(REFERENCE_S3_FRAME)
    await _settle(seen, 1)
    unsubscribe()
    unsubscribe()  # idempotent
    assert await client.send(REFERENCE_S3_FRAME) == [ACK_1]
    await _settle(seen, 1)
    assert len(seen) == 1


async def _legacy_register_callback(server: DMPStatusServer, client: S3Client, _: pytest.LogCaptureFixture) -> None:
    seen: list[S3Message] = []
    # As in 1.x (a set of callbacks), registering the same callback twice delivers each message once.
    for _attempt in range(2):
        with pytest.warns(DeprecationWarning, match=r"register_callback\(\) is deprecated"):
            unsubscribe = server.register_callback(seen.append)
    await client.send(s3_frame(ARMED, minutes_ago=3))
    await _settle(seen, 1)
    unsubscribe()
    assert seen == [
        S3Message(
            account="1",
            definition="Zq",
            type_code="CL",
            fields=ARMED.split("\\"),
            raw=ARMED,
            minutes_ago=3,
        )
    ]


async def _slow_callback(server: DMPStatusServer, client: S3Client, _: pytest.LogCaptureFixture) -> None:
    release = asyncio.Event()
    seen: list[ParsedEvent] = []

    async def slow(event: ParsedEvent) -> None:
        seen.append(event)
        await release.wait()

    server.subscribe(slow)
    # The ACK goes out before dispatch: a callback still running does not hold the next frame's ACK.
    try:
        replies = [await client.send(REFERENCE_S3_FRAME) for _ in range(2)]
    finally:
        release.set()
    assert replies == [[ACK_1], [ACK_1]]
    await _settle(seen, 2)


async def _overflow(server: DMPStatusServer, client: S3Client, caplog: pytest.LogCaptureFixture) -> None:
    release = asyncio.Event()
    seen: list[int | None] = []

    async def slow(event: ParsedEvent) -> None:
        seen.append(event.zone_number)
        await release.wait()

    server.subscribe(slow)
    # queue_size=2: zone 1 is in the callback; 2 and 3 fill the queue; 4 and 5 each drop the oldest.
    try:
        replies = [await client.send(_zone(zone)) for zone in range(1, 6)]
    finally:
        release.set()
    assert replies == [[ACK_1]] * 5
    await _settle(seen, 3)
    assert seen == [1, 4, 5]
    assert len([r for r in caplog.records if r.name == _LOGGER and r.levelno == logging.WARNING]) == 1


async def _swallowed_cancel(server: DMPStatusServer, client: S3Client, _: pytest.LogCaptureFixture) -> None:
    entered = asyncio.Event()

    async def stubborn(_: ParsedEvent) -> None:
        entered.set()
        with contextlib.suppress(asyncio.CancelledError):  # treats cancellation as "give up this event"
            await asyncio.sleep(10)

    server.subscribe(stubborn)
    await client.send(REFERENCE_S3_FRAME)
    await asyncio.wait_for(entered.wait(), 2)
    await asyncio.wait_for(server.stop(), 2)


@pytest.mark.parametrize(
    ("scenario", "queue_size"),
    [
        pytest.param(_raising_callback_isolated, 256, id="raising-callback-isolated-and-logged"),
        pytest.param(_unsubscribe_stops_delivery, 256, id="unsubscribe-stops-delivery"),
        pytest.param(_legacy_register_callback, 256, id="legacy-register-callback-gets-s3message"),
        pytest.param(_slow_callback, 256, id="slow-callback-does-not-delay-ack"),
        pytest.param(_overflow, 2, id="overflow-drops-oldest-one-warning"),
        pytest.param(_swallowed_cancel, 256, id="callback-swallowing-cancel-does-not-hang-stop"),
    ],
)
async def test_dispatch_policy(
    started: Callable[..., Awaitable[DMPStatusServer]],
    caplog: pytest.LogCaptureFixture,
    scenario: Callable[[DMPStatusServer, S3Client, pytest.LogCaptureFixture], Awaitable[None]],
    queue_size: int,
) -> None:
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    server = await started(queue_size=queue_size)
    async with S3Client("127.0.0.1", server.port) as client:
        await scenario(server, client, caplog)


@pytest.mark.parametrize(
    ("factory", "limits"),
    [
        pytest.param(DMPStatusServer, {"queue_size": 0}, id="queue-size-0-unbounded"),
        pytest.param(DMPStatusServer, {"max_connections": 0}, id="max-connections-0"),
        pytest.param(DMPStatusServer, {"idle_timeout": 0.0}, id="idle-timeout-0"),
        pytest.param(DMPStatusServerSync, {"queue_size": -1}, id="sync-queue-size-negative"),
    ],
)
def test_invalid_limits_rejected(factory: Callable[..., object], limits: dict[str, float]) -> None:
    with pytest.raises(DMPInvalidParameterError):
        factory("127.0.0.1", 0, **limits)


async def test_connection_after_stop_is_closed_unanswered() -> None:
    # A connection accepted just before stop() whose handler runs after it gets no ACK: its event would be lost.
    server = DMPStatusServer("127.0.0.1", 0)
    await server.start()
    await server.stop()
    ours, panel = socket.socketpair()
    with panel:
        reader, writer = await asyncio.open_connection(sock=ours)
        panel.sendall(REFERENCE_S3_FRAME)
        await asyncio.wait_for(server._handle_client(reader, writer), 1)
        await writer.wait_closed()
        panel.settimeout(1)
        try:
            answer = panel.recv(64)
        except ConnectionResetError:  # Linux resets the peer of a socket closed with its frame unread
            answer = b""
        assert answer == b""


async def test_stop_does_not_wait_for_a_peer_that_never_reads() -> None:
    server = DMPStatusServer("127.0.0.1", 0, idle_timeout=30)
    await server.start()
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
    sock.setblocking(False)  # noqa: FBT003 - socket API
    await asyncio.get_running_loop().sock_connect(sock, ("127.0.0.1", server.port))
    _, writer = await asyncio.open_connection(sock=sock)
    writer.write(s3_frame("za\\") * 150_000)  # valid non-event frames: one 8-byte ACK each, never read
    try:
        async with asyncio.timeout(10):  # until the listener's reply buffer backs up (its handler waits in drain)
            while not any(w.transport.get_write_buffer_size() for w in server._writers):  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        await asyncio.wait_for(server.stop(), 2)
    finally:
        writer.transport.abort()
        await server.stop()


def _dispatch_workers() -> int:
    return len([task for task in asyncio.all_tasks() if task.get_name() == "pydmp-s3-dispatch"])


async def test_start_stop_idempotence() -> None:
    srv = DMPStatusServer(host="127.0.0.1", port=0)
    # Overlapping starts bind once (no second, leaked listener and worker), and a later start is a no-op.
    await asyncio.gather(srv.start(), srv.start())
    await srv.start()
    assert (srv.port != 0, _dispatch_workers()) == (True, 1)
    await srv.stop()
    assert _dispatch_workers() == 0
    # Second stop is no-op and should not raise
    await srv.stop()
    assert srv.port == 0  # stopped: the configured port
