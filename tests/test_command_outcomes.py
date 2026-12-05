"""Every reply to a control command decides exactly one outcome (docs/protocol.md "Control commands").

Each row scripts the reply token the fake panel sends to one command and checks the return value or
the one typed exception, and that exactly that one request reached the panel.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pydmp import Area, Zone
from pydmp.exceptions import (
    DMPAreaError,
    DMPArmRefusedError,
    DMPCommandRejectedError,
    DMPConnectionError,
    DMPInvalidResponseError,
    DMPOutputError,
    DMPSessionExpiredError,
    DMPZoneError,
)
from pydmp.model.results import ArmResult, FaultedZone
from pydmp.wire.codes import NakCode

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydmp import DMPPanel
    from pydmp.testing import FakePanel

type Action = Callable[[DMPPanel], Awaitable[object]]


def _arm(panel: DMPPanel) -> Awaitable[object]:
    return panel.arm_areas([1])


def _disarm(panel: DMPPanel) -> Awaitable[object]:
    return panel.disarm_areas([1])


def _bypass(panel: DMPPanel) -> Awaitable[object]:
    return panel.bypass_zone(1)


def _restore(panel: DMPPanel) -> Awaitable[object]:
    return panel.restore_zone(1)


def _output(panel: DMPPanel) -> Awaitable[object]:
    return panel.set_output(1, "S")


def _sensor_reset(panel: DMPPanel) -> Awaitable[object]:
    return panel.sensor_reset()


def _zone_handle_bypass(panel: DMPPanel) -> Awaitable[object]:
    return Zone(panel, 1).bypass()


def _zone_5_bypass(panel: DMPPanel) -> Awaitable[object]:
    return Zone(panel, 5, name="Front").bypass()


def _zone_5_restore(panel: DMPPanel) -> Awaitable[object]:
    return Zone(panel, 5, name="Front").restore()


async def _area_arm_state(panel: DMPPanel) -> object:
    area = Area(panel, 1)
    await area.arm(bypass_faulted=True, force_arm=False, instant=True)
    return area.state


async def _area_disarm_state(panel: DMPPanel) -> object:
    area = Area(panel, 1)
    await area.disarm()
    return area.state


_FAULTED = "003" + "HALL MOTION".ljust(16) + "005" + "GARAGE".ljust(16)


@pytest.mark.parametrize(
    ("action", "script", "expected", "fields"),
    [
        pytest.param(_arm, ("!C01,NNN", "+C"), ArmResult(areas=(1,), bypassed=False, forced=False), {}, id="arm +C"),
        pytest.param(_arm, ("!C01,NNN", "+CB"), ArmResult(areas=(1,), bypassed=True, forced=False), {}, id="arm +CB"),
        pytest.param(_arm, ("!C01,NNN", "+CF"), ArmResult(areas=(1,), bypassed=False, forced=True), {}, id="arm +CF"),
        pytest.param(
            _arm,
            ("!C01,NNN", "-CS" + _FAULTED),
            DMPArmRefusedError,
            {
                "faulted_zones": (FaultedZone(zone=3, name="HALL MOTION"), FaultedZone(zone=5, name="GARAGE")),
                "code": NakCode.CS,
            },
            id="arm -CS+rows",
        ),
        pytest.param(_arm, ("!C01,NNN", "-CA"), DMPAreaError, {"code": NakCode.CA}, id="arm -CA"),
        pytest.param(
            _disarm,
            ("!O01", "-OO"),
            DMPAreaError,
            {"text": "Command disabled in panel.", "command": "disarm"},
            id="-OO",
        ),
        pytest.param(_bypass, ("!X001", "-XP"), DMPZoneError, {"code": NakCode.XP}, id="bypass -XP"),
        pytest.param(_restore, ("!Y001", "-YU"), DMPZoneError, {"code": NakCode.YU}, id="restore -YU"),
        pytest.param(_output, ("!Q001S", "-Q"), DMPOutputError, {"code": NakCode.Q}, id="set_output -Q"),
        pytest.param(_sensor_reset, ("!E001", "+E"), None, {}, id="sensor_reset +E"),
        pytest.param(_bypass, ("!X001", "--"), DMPCommandRejectedError, {"command": "bypass_zone"}, id="--"),
        pytest.param(_sensor_reset, ("!E001", "+V"), DMPSessionExpiredError, {}, id="+V"),
        pytest.param(_arm, ("!C01,NNN", "+X"), DMPInvalidResponseError, {}, id="arm answered +X (desync)"),
        pytest.param(
            _bypass, ("!X001", "-CS" + _FAULTED), DMPInvalidResponseError, {}, id="bypass answered -CS (desync)"
        ),
        pytest.param(_zone_handle_bypass, ("!X001", None), DMPConnectionError, {}, id="Zone.bypass after drop"),
        pytest.param(_zone_5_bypass, ("!X005", "+X"), None, {}, id="zone-bypass-ack (Zone.bypass sends !X005)"),
        pytest.param(_zone_5_restore, ("!Y005", "+Y"), None, {}, id="zone-restore-ack (Zone.restore sends !Y005)"),
        # An accepted arm or disarm invents no state: Area.state changes only on the next read (unread: None).
        pytest.param(_area_arm_state, ("!C01,YNY", "+C"), None, {}, id="Area.arm +C keeps state"),
        pytest.param(_area_disarm_state, ("!O01", "+O"), None, {}, id="Area.disarm +O keeps state"),
    ],
)
async def test_command_outcomes(
    fake_panel: FakePanel,
    connected_panel: DMPPanel,
    *,
    action: Action,
    script: tuple[str, str | None],
    expected: object,
    fields: dict[str, object],
) -> None:
    request_body, reply = script
    if reply is None:
        fake_panel.drop()
    else:
        fake_panel.script(request_body, reply)
    if isinstance(expected, type) and issubclass(expected, Exception):
        with pytest.raises(expected) as caught:
            await action(connected_panel)
        assert type(caught.value) is expected
        assert {name: getattr(caught.value, name) for name in fields} == fields
    else:
        assert await action(connected_panel) == expected
    # One request per command, never a retry; a dropped connection never receives it.
    sent = [] if reply is None else [f"@    1{request_body}\r".encode()]
    assert list(fake_panel.requests[1:]) == sent
