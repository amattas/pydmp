"""``Session``: one typed request/reply at a time over the transport (docs/protocol.md "Framing", "Session")."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import (
    DMPConnectionError,
    DMPInvalidParameterError,
    DMPTimeoutError,
)
from pydmp.session.session import Session
from pydmp.session.transport import IntervalPacer
from pydmp.wire import registry
from pydmp.wire.codes import AuthFailure
from pydmp.wire.replies import LoginAccepted, LoginRefused
from pydmp.wire.spec import CommandSpec

if TYPE_CHECKING:
    from pydmp import DMPPanel
    from pydmp.testing import FakePanel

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


@pytest.mark.parametrize("case", ["unregistered-spec", "cursor-without-lock"])
async def test_request_refused_before_send(fake_panel: FakePanel, case: str) -> None:
    # "Do not send": a spec outside wire.registry (here !E004, initialise) can never reach the wire.
    # Session: ?WA/?WB/?WX share cursor state, so a cursor command is sent only inside session.cursor().
    session = await _session(fake_panel, login=False)
    if case == "unregistered-spec":
        with pytest.raises(DMPInvalidParameterError):
            await session.request(CommandSpec(name="initialise_users", template="!E004").build())
    else:
        with pytest.raises(RuntimeError):
            await session.request(registry.ZONE_SCAN_NEXT.build())
    assert fake_panel.requests == ()
    await session.close()


async def test_concurrent_scans_do_not_interleave(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    # Session: a ?WB scan owns the cursor from its seed to its last page; a control command may run
    # between pages (it shares only the wire).
    fake_panel.script("!X001", "+X")
    await asyncio.gather(
        connected_panel.update_status(), connected_panel.update_status(), connected_panel.bypass_zone(1)
    )
    scans = [request[6:-1] for request in fake_panel.requests[1:] if request[6:9] == b"?WB"]
    assert scans == ([b"?WB**Y001"] + [b"?WB"] * 10) * 2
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
