"""Arm/disarm: three flags, 1-32 areas, validation before I/O, NAK handling, concatenation."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from pydmp.exceptions import DMPConnectionError, DMPInvalidParameterError
from pydmp.panel import DMPPanel
from pydmp.wire.spec import CommandSpec

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydmp.testing import FakePanel

_KEY = "ABCD1234"
_LOGIN = b"@    1!V2ABCD1234\r"


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("areas", "bypass", "force", "instant", "body"),
    [
        pytest.param([1], True, False, True, b"!C01,YNY", id="bypass-instant"),
        pytest.param([2], False, True, False, b"!C02,NYN", id="force-no-instant"),
        # Arm !C: always send all three flags; instant=None is N.
        pytest.param([3], False, False, None, b"!C03,NNN", id="default-instant"),
    ],
)
async def test_arm_areas_flag_variants(
    fake_panel: FakePanel, areas: list[int], *, bypass: bool, force: bool, instant: bool | None, body: bytes
) -> None:
    fake_panel.script("!C", "+C")
    panel = DMPPanel(port=fake_panel.port)
    await panel.connect(fake_panel.host, "1", _KEY)
    try:
        await panel.arm_areas(areas, bypass_faulted=bypass, force_arm=force, instant=instant)
    finally:
        await panel.disconnect()
    assert fake_panel.requests[1] == b"@    1" + body + b"\r"


async def _arm_33(panel: DMPPanel) -> None:
    await panel.arm_areas([33])


async def _disarm_empty(panel: DMPPanel) -> None:
    await panel.disarm_areas([])


async def _send_unregistered(panel: DMPPanel) -> None:
    # Do not send: !E004 initialises users; a spec outside the registry must never be sent.
    await panel._send_command(CommandSpec(name="initialise_users", template="!E004").build())


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("key", "action"),
    [
        pytest.param("TOOLONGKEY", None, id="connect-long-key"),
        pytest.param(_KEY, _arm_33, id="arm-33"),
        pytest.param(_KEY, _disarm_empty, id="disarm-empty"),
        pytest.param(_KEY, _send_unregistered, id="unregistered-spec"),
    ],
)
async def test_invalid_values_never_reach_the_wire(
    fake_panel: FakePanel, key: str, action: Callable[[DMPPanel], Awaitable[None]] | None
) -> None:
    panel = DMPPanel(port=fake_panel.port)
    if action is None:
        with pytest.raises(DMPInvalidParameterError):
            await panel.connect(fake_panel.host, "1", key)
        assert not panel.is_connected
        expected: tuple[bytes, ...] = ()
    else:
        await panel.connect(fake_panel.host, "1", key)
        with pytest.raises(DMPInvalidParameterError):
            await action(panel)
        expected = (_LOGIN,)
    await asyncio.sleep(0.05)
    try:
        assert fake_panel.requests == expected
    finally:
        await panel.disconnect()


async def test_arm_areas_nak_and_concatenation(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    # NAK handling on both arm and disarm, plus the two-digit area concatenation and
    # flag-passthrough assertions.
    fake_panel.script("!C", "-CA")
    fake_panel.script("!O", "-OA")
    fake_panel.script("!O", "+O")

    with pytest.raises(DMPConnectionError):
        await connected_panel.arm_areas([1, 2], bypass_faulted=True, force_arm=False, instant=True)
    with pytest.raises(DMPConnectionError):
        await connected_panel.disarm_areas([1, 2])
    # Successful disarm path
    await connected_panel.disarm_areas([3, 4])

    # Two-digit areas concatenated, then the three flags.
    assert fake_panel.requests[1:] == (b"@    1!C0102,YNY\r", b"@    1!O0102\r", b"@    1!O0304\r")
