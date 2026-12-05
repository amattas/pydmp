"""Arm/disarm: three flags, 1-32 areas, validation before I/O, NAK handling, concatenation."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast

import pytest

from pydmp.area import Area
from pydmp.exceptions import DMPConnectionError, DMPInvalidParameterError
from pydmp.output import Output
from pydmp.panel import DMPPanel
from pydmp.wire import registry
from pydmp.wire.spec import CommandSpec, Request
from tests.fakes import cast_transport

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydmp.testing import FakePanel

_KEY = "ABCD1234"
_LOGIN = b"@    1!V2ABCD1234\r"


def _connected_panel() -> DMPPanel:
    p = DMPPanel()

    class _Conn:
        is_connected = True

    p._connection = cast_transport(_Conn())
    return p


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


async def _send_setstate_body(panel: DMPPanel) -> None:
    # A registry request whose body was swapped after build (bypassing the validators) is never sent.
    request = registry.LOGOUT.build()
    # The slots dataclass hook mypy does not model.
    request.__setstate__((registry.LOGOUT, (), None, "!E004"))  # type: ignore[attr-defined]
    await panel._send_command(request)


async def _arm_instant_str(panel: DMPPanel) -> None:
    await panel.arm_areas([1], instant=cast("bool", "N"))


async def _arm_bypass_int(panel: DMPPanel) -> None:
    await panel.arm_areas([1], bypass_faulted=cast("bool", 1))


async def _area_arm_instant_str(panel: DMPPanel) -> None:
    await Area(panel, 3).arm(instant=cast("bool", "False"))


async def _output_mode_x(panel: DMPPanel) -> None:
    # Outputs !Q: the panel never rejects on M; Output.set_mode keeps the documented error type.
    await Output(panel, 1).set_mode("X")


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("key", "action"),
    [
        pytest.param("TOOLONGKEY", None, id="connect-long-key"),
        pytest.param(_KEY, _arm_33, id="arm-33"),
        pytest.param(_KEY, _disarm_empty, id="disarm-empty"),
        pytest.param(_KEY, _send_unregistered, id="unregistered-spec"),
        pytest.param(_KEY, _send_setstate_body, id="request-setstate-body"),
        # Arm !C flags are bool only; instant=None alone maps to N.
        pytest.param(_KEY, _arm_instant_str, id="arm-instant-str"),
        pytest.param(_KEY, _arm_bypass_int, id="arm-bypass-int"),
        pytest.param(_KEY, _area_arm_instant_str, id="area-arm-instant-str"),
        pytest.param(_KEY, _output_mode_x, id="output-set-mode-X"),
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


async def test_arm_areas_nak_and_concatenation(monkeypatch: pytest.MonkeyPatch) -> None:
    # Merge of test_panel_arming_flags.py::test_disarm_nak and
    # test_panel_commands.py::test_arm_areas_builds_and_handles_nak: NAK
    # handling on both arm and disarm, plus the two-digit area concatenation
    # and flag-passthrough assertions.
    sent: list[str] = []

    async def fake_send(self: DMPPanel, request: Request) -> str:
        del self
        sent.append(request.body)
        return "NAK"

    p = _connected_panel()
    monkeypatch.setattr(DMPPanel, "_send_command", fake_send)

    with pytest.raises(DMPConnectionError):
        await p.arm_areas([1, 2], bypass_faulted=True, force_arm=False, instant=True)

    # Two-digit areas concatenated, then the three flags.
    assert sent == ["!C0102,YNY"]

    async def nak_send(self: DMPPanel, request: Request) -> str:
        del self, request
        return "NAK"

    monkeypatch.setattr(DMPPanel, "_send_command", nak_send)
    with pytest.raises(DMPConnectionError):
        await p.disarm_areas([1, 2])

    # Successful disarm path
    async def ok_send(self: DMPPanel, request: Request) -> str:
        del self, request
        return "ACK"

    monkeypatch.setattr(DMPPanel, "_send_command", ok_send)
    await p.disarm_areas([3, 4])
