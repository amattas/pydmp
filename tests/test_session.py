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
from pydmp.wire.replies import LoginAccepted
from pydmp.wire.spec import CommandSpec

if TYPE_CHECKING:
    from pydmp.testing import FakePanel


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


@pytest.mark.parametrize("case", ["unregistered-spec"])
async def test_request_refused_before_send(fake_panel: FakePanel, case: str) -> None:
    # "Do not send": a spec outside wire.registry (here !E004, initialise) can never reach the wire.
    del case
    session = await _session(fake_panel, login=False)
    with pytest.raises(DMPInvalidParameterError):
        await session.request(CommandSpec(name="initialise_users", template="!E004").build())
    assert fake_panel.requests == ()
    await session.close()
