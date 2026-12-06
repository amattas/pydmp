"""``Session``: one typed request/reply at a time over the transport (docs/protocol.md "Framing", "Session")."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import (
    DMPConnectionError,
    DMPInvalidParameterError,
    DMPSessionExpiredError,
    DMPTimeoutError,
)
from pydmp.session.session import Session
from pydmp.session.transport import IntervalPacer
from pydmp.wire import registry
from pydmp.wire.codes import AckCode, AuthFailure
from pydmp.wire.replies import Ack, KeepAlive, LoginAccepted, LoginRefused
from pydmp.wire.spec import CommandSpec

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydmp import DMPPanel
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


@pytest.mark.parametrize("interruption", ["timeout", "cancel"])
async def test_request_interrupted_closes_session(fake_panel: FakePanel, interruption: str) -> None:
    # Framing: a reply that arrives after its request gave up must never answer the next request.
    session = await _session(fake_panel, reply_timeout=0.2)
    sensor_reset = registry.SENSOR_RESET.build(selector="001")
    if interruption == "timeout":
        fake_panel.hold()
        with pytest.raises(DMPTimeoutError):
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
@pytest.mark.parametrize("row", ["logout-first", "raw-second-v2"])
async def test_relogin_on_open_socket_sends_logout_first(panel_target: PanelTarget, row: str) -> None:
    # Logout !V0: "Send it before logging in again on the same socket"; Login !V2 [bench] open item 2: a
    # second !V2 on a logged-in session gets -VB.
    session = Session(account=panel_target.account)
    await session.open(panel_target.host, panel_target.port, timeout=2.0)
    try:
        await session.login(panel_target.key)
        if row == "raw-second-v2":
            if panel_target.fake is not None:
                pytest.skip("bench only: the fake's -VB rule is pinned by test_fake_session_rules")
            assert await session.request(registry.LOGIN.build(key=panel_target.key)) == LoginRefused(AuthFailure.BUSY)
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
    fake.script("!H", "*H", _STRAY_P)
    fake.script("!E001", "+E")
    with caplog.at_level(logging.WARNING, logger="pydmp"):
        assert await session.request(registry.KEEP_ALIVE.build()) == KeepAlive()
        assert await session.request(_SENSOR_RESET) == Ack(AckCode.E)
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert "Data" in caplog.text
    assert "1A2B3C4D5E6F" not in caplog.text


async def _late_keep_alive_reply(session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture) -> None:
    del caplog
    fake.script("!X001", "*H", "+X")
    assert await session.request(registry.BYPASS_ZONE.build(zone=1)) == Ack(AckCode.X)


async def _command_answered_plus_v(session: Session, fake: FakePanel, caplog: pytest.LogCaptureFixture) -> None:
    del caplog
    fake.script("!E001", "+V")
    with pytest.raises(DMPSessionExpiredError):
        await session.request(_SENSOR_RESET)


_SCRIPTED = {
    "stray-after-reply": (_stray_after_reply, None),
    "late-*H-while-pending": (_late_keep_alive_reply, None),
    "command-answered-+V": (_command_answered_plus_v, DMPSessionExpiredError),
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
        with pytest.raises(expected):
            await session.request(_SENSOR_RESET)
        if fake is not None:
            await asyncio.sleep(0.05)
            assert len(fake.requests) == sent
    finally:
        closed.cancel()
        await session.close()
