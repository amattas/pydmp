"""``Session``: one typed request/reply at a time over the transport (docs/protocol.md "Framing", "Session")."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import time
from functools import partial
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import (
    DMPConnectionError,
    DMPInvalidParameterError,
    DMPInvalidResponseError,
    DMPSessionExpiredError,
    DMPTimeoutError,
)
from pydmp.session.session import Session
from pydmp.session.transport import IntervalPacer
from pydmp.wire import registry
from pydmp.wire.codes import AckCode, AuthFailure
from pydmp.wire.replies import Ack, KeepAlive, LoginAccepted, LoginRefused, Reply
from pydmp.wire.spec import CommandSpec

from .fakes import FakeWriter, as_stream_writer

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydmp import DMPPanel
    from pydmp.session.transport import ConnectionFactory
    from pydmp.testing import FakePanel
    from pydmp.wire.spec import Request

    from .bench import PanelTarget


async def _session(fake: FakePanel, *, reply_timeout: float = 1.0, login: bool = True) -> Session:
    session = Session(account=fake.scenario.account, pacer=IntervalPacer(0))
    await session.open(fake.host, fake.port, timeout=reply_timeout)
    if login:
        assert isinstance(await session.login(fake.scenario.key), LoginAccepted)
    return session


async def _wait_for_request(fake: FakePanel, count: int) -> None:
    while len(fake.requests) < count:  # noqa: ASYNC110 - the fake records requests on its own thread
        await asyncio.sleep(0.01)


def _fed_connection() -> tuple[ConnectionFactory, Callable[[str], None], FakeWriter]:
    """A connection whose replies the test feeds by hand (``feed(body)``), and the writer it records into."""
    reader = asyncio.StreamReader()
    writer = FakeWriter()

    def feed(body: str) -> None:
        reader.feed_data(b"\x02@     1" + body.encode() + b"\r\x00")

    async def connect(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        del host, port
        return reader, as_stream_writer(writer)

    return connect, feed, writer


@pytest.mark.parametrize("interruption", ["timeout", "cancel", "desync", "undecodable"])
async def test_request_interrupted_closes_session(fake_panel: FakePanel, interruption: str) -> None:
    # Framing: a reply that arrives after its request gave up must never answer the next request. A
    # reply to another command (desync) or an undecodable one means the real reply may still be queued.
    session = await _session(fake_panel, reply_timeout=0.2)
    sensor_reset = registry.SENSOR_RESET.build(selector="001")
    if interruption == "timeout":
        fake_panel.hold()
        with pytest.raises(DMPTimeoutError):
            await session.request(sensor_reset)
    elif interruption in {"desync", "undecodable"}:
        fake_panel.script("!E001", "+X" if interruption == "desync" else "+ZZ")
        with pytest.raises(DMPInvalidResponseError):
            await session.request(sensor_reset)
    else:
        fake_panel.script("!E001")  # recorded, never answered
        task = asyncio.create_task(session.request(sensor_reset))
        await _wait_for_request(fake_panel, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not session.is_connected
    with pytest.raises(DMPConnectionError):
        await session.request(registry.KEEP_ALIVE.build())
    assert fake_panel.requests[-1] == b"@    1!E001\r"


@pytest.mark.parametrize("row", ["overlapping-close", "cancelled-close"])
async def test_close_always_closes_the_socket(row: str) -> None:
    # A close() that overlaps another (a request's own close on timeout and the panel's teardown) returns only
    # once the socket is closed, and a close() cancelled while it waits for the reader never leaks the socket.
    connect, _feed, writer = _fed_connection()
    session = Session(account="1", pacer=IntervalPacer(0), connection_factory=connect)
    await session.open("panel", 2011, timeout=1.0)
    first = asyncio.create_task(session.close())
    await asyncio.sleep(0)  # the first close() now waits for the reader task to end
    if row == "overlapping-close":
        await session.close()
    else:
        first.cancel()
        await asyncio.wait([first])
        await asyncio.sleep(0.01)
    assert writer.closed
    await asyncio.wait([first])


@pytest.mark.parametrize(
    ("make_request", "raises"),
    [
        # "Do not send": a spec outside wire.registry (here !E004, initialise) can never reach the wire.
        pytest.param(
            lambda: CommandSpec(name="initialise_users", template="!E004").build(),
            DMPInvalidParameterError,
            id="unregistered-spec",
        ),
        # Session: ?WA/?WB/?WX share cursor state, so a cursor command is sent only inside session.cursor().
        pytest.param(registry.ZONE_SCAN_NEXT.build, RuntimeError, id="cursor-without-lock"),
        # Get time ?EM: the event window lives in the session, so a clock read never interleaves with ?EI.
        pytest.param(registry.GET_CLOCK.build, RuntimeError, id="cursor-without-lock-get-clock (?EM)"),
    ],
)
async def test_request_refused_before_send(
    fake_panel: FakePanel, make_request: Callable[[], Request], raises: type[Exception]
) -> None:
    session = await _session(fake_panel, login=False)
    with pytest.raises(raises):
        await session.request(make_request())
    assert fake_panel.requests == ()
    await session.close()


async def test_concurrent_scans_do_not_interleave(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    # Session: a ?WB scan owns the cursor from its seed to its last page; a control command may run
    # between pages (it shares only the wire).
    fake_panel.script("!X001", "+X")
    await asyncio.gather(connected_panel.refresh(), connected_panel.refresh(), connected_panel.bypass_zone(1))
    scans = [request[6:-1] for request in fake_panel.requests[1:] if request[6:9] == b"?WB"]
    # The default scenario's scan: one page per area, then *WB-; each scan runs whole before the other.
    assert scans == [b"?WB**Y001", b"?WB", b"?WB"] * 2
    assert b"@    1!X001\r" in fake_panel.requests
    assert [zone.number for zone in await connected_panel.get_zones()] == [1, 2, 3]
    assert [area.number for area in await connected_panel.get_areas()] == [1, 2]


@pytest.mark.bench
@pytest.mark.parametrize(
    "row", ["logout-first", "raw-second-v2", "logout-answered-by-another-command", "keep-alive-waits-for-relogin"]
)
async def test_relogin_on_open_socket_sends_logout_first(panel_target: PanelTarget, row: str) -> None:
    # Logout !V0: "Send it before logging in again on the same socket"; Login !V2 [bench] open item 2: a
    # second !V2 on a logged-in session gets -VB. A !V0 reply that is not +V fails the login as a
    # connection error. !V0 and !V2 go out back to back: a request queued meanwhile would meet a logged-out
    # session.
    session = Session(account=panel_target.account)
    await session.open(panel_target.host, panel_target.port, timeout=2.0)
    try:
        await session.login(panel_target.key)
        if row == "keep-alive-waits-for-relogin":
            relogin = asyncio.create_task(session.login(panel_target.key))
            await asyncio.sleep(0)  # the re-login now holds the wire for its !V0
            keep_alive = asyncio.create_task(session.request(registry.KEEP_ALIVE.build()))
            relogged, kept = await asyncio.gather(relogin, keep_alive, return_exceptions=True)
            assert isinstance(relogged, LoginAccepted)
            assert kept == KeepAlive()
            if panel_target.fake is not None:
                assert [frame[6:9] for frame in panel_target.fake.requests] == [b"!V2", b"!V0", b"!V2", b"!H\r"]
            return
        if row == "raw-second-v2":
            if panel_target.fake is not None:
                pytest.skip("bench only: the fake's -VB rule is pinned by test_fake_session_rules")
            assert await session.request(registry.LOGIN.build(key=panel_target.key)) == LoginRefused(AuthFailure.BUSY)
            return
        if row == "logout-answered-by-another-command":
            if panel_target.fake is None:
                pytest.skip("fake only: the reply is scripted")
            panel_target.fake.script("!V0", "+X")
            with pytest.raises(DMPConnectionError):
                await session.login(panel_target.key)
            return
        assert isinstance(await session.login(panel_target.key), LoginAccepted)
        if panel_target.fake is not None:
            assert [frame[6:9] for frame in panel_target.fake.requests] == [b"!V2", b"!V0", b"!V2"]
    finally:
        await session.close()


_STRAY_P = "*P=00011A2B3C4D5E6F0A1B2C000000000000010125----YNN000000ALICE\x1e----"
_IDLE_EXPIRY_WAIT = 95.0  # Framing/Session [bench] open item 2: the panel's idle timeout is 90 s
_SENSOR_RESET = registry.SENSOR_RESET.build(selector="001")


async def _stray_after_reply(session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture) -> None:
    # The peer controls how many stray frames arrive: WARNING only on the 1st, 2nd, 4th, 8th... drop.
    fake.script("!H", "*H", _STRAY_P, _STRAY_P, _STRAY_P)
    fake.script("!E001", "+E")
    with caplog.at_level(logging.WARNING, logger="pydmp"):
        assert await session.request(registry.KEEP_ALIVE.build()) == KeepAlive()
        assert await session.request(_SENSOR_RESET) == Ack(AckCode.E)
    assert [record.levelno for record in caplog.records] == [logging.WARNING] * 2
    assert "Data" in caplog.text
    assert "1A2B3C4D5E6F" not in caplog.text


async def _drop_while_sending(session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture) -> None:
    # The reader fails the pending reply while the send still waits on the pacer: the caller gets one
    # DMPConnectionError and asyncio never logs an unretrieved future exception.
    del session
    paced = Session(account=fake.scenario.account, pacer=IntervalPacer(0.3))
    await paced.open(fake.host, fake.port, timeout=2.0)
    try:
        await paced.login(fake.scenario.key)  # the next send waits 0.3 s for its turn
        fake.drop()
        with caplog.at_level(logging.ERROR, logger="asyncio"):
            with pytest.raises(DMPConnectionError):
                await paced.request(_SENSOR_RESET)
            gc.collect()
    finally:
        await paced.close()
    assert "never retrieved" not in caplog.text


async def _stray_during_pacing(session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture) -> None:
    # A stray frame that arrives while the next request still waits for its send turn is dropped: the
    # request's reply slot opens only when its frame goes on the wire.
    del session, fake, caplog
    connect, feed, _writer = _fed_connection()

    class _StrayPacer:
        async def wait_turn(self) -> None:
            feed(_STRAY_P)
            await asyncio.sleep(0.01)  # the reader routes the stray before the frame is written
            asyncio.get_running_loop().call_later(0.01, feed, "+E")

    paced = Session(account="1", pacer=_StrayPacer(), connection_factory=connect)
    await paced.open("panel", 2011, timeout=1.0)
    try:
        assert await paced.request(_SENSOR_RESET) == Ack(AckCode.E)
    finally:
        await paced.close()


async def _late_keep_alive_reply(session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture) -> None:
    del caplog
    fake.script("!X001", "*H", "+X")
    assert await session.request(registry.BYPASS_ZONE.build(zone=1)) == Ack(AckCode.X)


async def _after_keep_alive_timeout(
    late: str | None, session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture
) -> None:
    # Keep-alive !H: a timed-out !H leaves the session open, but its late reply (any kind: a -- counts as a
    # keep-alive miss as well) must never answer the next request. That request first waits for it; a late
    # +V still ends the session, and if no reply comes the session closes. Either way nothing is sent.
    del session, fake, caplog
    connect, feed, writer = _fed_connection()
    fed = Session(account="1", pacer=IntervalPacer(0), connection_factory=connect)
    await fed.open("panel", 2011, timeout=0.2)
    try:
        with pytest.raises(DMPTimeoutError):
            await fed.request(registry.KEEP_ALIVE.build())
        assert fed.is_connected
        if late is not None:
            asyncio.get_running_loop().call_later(0.05, feed, late)
        if late == "--":
            asyncio.get_running_loop().call_later(0.1, feed, "+X")
            assert await fed.request(registry.BYPASS_ZONE.build(zone=1)) == Ack(AckCode.X)
            return
        with pytest.raises(DMPTimeoutError if late is None else DMPSessionExpiredError):
            await fed.request(registry.BYPASS_ZONE.build(zone=1))
        assert not fed.is_connected
        assert b"!X001" not in writer.buffer
    finally:
        await fed.close()


async def _second_keep_alive_while_owed(session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture) -> None:
    # Keep-alive !H: the late-reply debt counts each timed-out !H. A second !H sent while the first one's
    # reply is owed must not take that late *H as its own; its own late reply (here --) is owed too, and the
    # next command waits for it instead of being answered by it. The session stays open throughout.
    del session, fake, caplog
    connect, feed, writer = _fed_connection()
    fed = Session(account="1", pacer=IntervalPacer(0), connection_factory=connect)
    await fed.open("panel", 2011, timeout=0.2)
    try:
        with pytest.raises(DMPTimeoutError):
            await fed.request(registry.KEEP_ALIVE.build())
        second = asyncio.ensure_future(fed.request(registry.KEEP_ALIVE.build()))
        await _written(writer, b"!H", 2)
        feed("*H")  # the first !H's late reply
        with contextlib.suppress(DMPTimeoutError):
            await second
        command = asyncio.ensure_future(fed.request(registry.BYPASS_ZONE.build(zone=1)))
        await asyncio.sleep(0.05)
        feed("--")  # the second !H's late reply: the first frame after !X goes on the wire, or before it
        await _written(writer, b"!X001", 1)
        feed("+X")
        assert await command == Ack(AckCode.X)
        assert fed.is_connected
    finally:
        await fed.close()


async def _keep_alive_debt(case: str, session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture) -> None:
    # Keep-alive !H: each timed-out !H owes exactly one late reply, and the next command waits for all of them.
    # "reply-at-keep-alive-deadline": the *H is read in the same loop turn its timeout fires, so the timed-out
    # slot took it: nothing is owed and the next command is sent and answered. "two-late-replies": two !H
    # time out, so the command waits for both late -- (it is not sent after the first) and gets its own +X.
    del session, fake, caplog
    connect, feed, writer = _fed_connection()
    fed = Session(account="1", pacer=IntervalPacer(0), connection_factory=connect)
    await fed.open("panel", 2011, timeout=0.2)
    loop = asyncio.get_running_loop()
    command: asyncio.Task[Reply] | None = None
    try:
        if case == "reply-at-keep-alive-deadline":

            def busy_past_deadline() -> None:
                time.sleep(0.3)  # the loop is busy as the 0.2 s timeout passes; the *H is then buffered
                feed("*H")

            loop.call_later(0.1, busy_past_deadline)
        with pytest.raises(DMPTimeoutError):
            await fed.request(registry.KEEP_ALIVE.build())
        if case == "two-late-replies":
            with pytest.raises(DMPTimeoutError):
                await fed.request(registry.KEEP_ALIVE.build())
        command = asyncio.ensure_future(fed.request(registry.BYPASS_ZONE.build(zone=1)))
        if case == "two-late-replies":
            await asyncio.sleep(0.02)
            feed("--")
            await asyncio.sleep(0.05)
            assert b"!X001" not in writer.buffer
            feed("--")
        await _written(writer, b"!X001", 1)
        feed("+X")
        assert await command == Ack(AckCode.X)
        assert fed.is_connected
    finally:
        await fed.close()
        if command is not None and command.done() and not command.cancelled():
            command.exception()  # retrieved: the assertion that failed already reports the outcome


async def _written(writer: FakeWriter, request: bytes, count: int) -> None:
    async with asyncio.timeout(2):
        while bytes(writer.buffer).count(request) < count:  # noqa: ASYNC110 - polls the recorded writes
            await asyncio.sleep(0.005)


async def _command_answered_plus_v(session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture) -> None:
    del caplog
    fake.script("!E001", "+V")
    with pytest.raises(DMPSessionExpiredError):
        await session.request(_SENSOR_RESET)


type _Action = Callable[[Session, FakePanel, pytest.LogCaptureFixture], Awaitable[None]]
_SCRIPTED: dict[str, tuple[_Action, type[DMPConnectionError] | None]] = {
    "stray-after-reply": (_stray_after_reply, None),
    "stray-during-pacing": (_stray_during_pacing, None),
    "late-*H-while-pending": (_late_keep_alive_reply, None),
    "late-reject-after-keep-alive-timeout": (partial(_after_keep_alive_timeout, "--"), None),
    "late-+V-after-keep-alive-timeout": (partial(_after_keep_alive_timeout, "+V"), None),
    "no-late-reply-after-keep-alive-timeout": (partial(_after_keep_alive_timeout, None), None),
    "stale-reply-of-second-keep-alive": (_second_keep_alive_while_owed, None),
    "reply-at-keep-alive-deadline": (partial(_keep_alive_debt, "reply-at-keep-alive-deadline"), None),
    "two-late-replies": (partial(_keep_alive_debt, "two-late-replies"), None),
    "command-answered-+V": (_command_answered_plus_v, DMPSessionExpiredError),
    "drop-while-sending": (_drop_while_sending, DMPConnectionError),
}


@pytest.mark.parametrize(
    "row",
    [*_SCRIPTED, pytest.param("idle-+V", marks=pytest.mark.bench), "idle-eof"],
)
async def test_unsolicited_frames(panel_target: PanelTarget, caplog: pytest.LogCaptureFixture, row: str) -> None:
    # Framing/Session: one reader takes every frame; a frame no pending request can take is dropped (logged
    # as kind and length only), and the panel's +V ends the session from any source, at once.
    fake = panel_target.fake
    session = Session(account=panel_target.account)
    await session.open(panel_target.host, panel_target.port, timeout=2.0 if fake is not None else 5.0)
    await session.login(panel_target.key)
    closed = asyncio.ensure_future(session.wait_closed())
    try:
        if row in _SCRIPTED:
            action, ends = _SCRIPTED[row]
            assert fake is not None
            await action(session, fake, caplog)
            await asyncio.sleep(0)
            assert (type(closed.result()) if closed.done() else None) is ends
            return
        sent = len(fake.requests) if fake is not None else 0
        if fake is not None:
            fake.drop() if row == "idle-eof" else fake.expire_session()
        expected = DMPConnectionError if row == "idle-eof" else DMPSessionExpiredError
        assert type(await asyncio.wait_for(closed, _IDLE_EXPIRY_WAIT)) is expected
        assert not session.is_connected  # an expired session is not connected, though its socket is open
        with pytest.raises(expected):
            await session.request(_SENSOR_RESET)
        if fake is not None:
            await asyncio.sleep(0.05)
            assert len(fake.requests) == sent
    finally:
        closed.cancel()
        await session.close()
