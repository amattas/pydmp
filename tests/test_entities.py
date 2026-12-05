from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, TypeVar, cast

import pytest

from pydmp import Area, AreaSync, Output, OutputSync, Zone, ZoneSync
from pydmp.const.events import DMPRealTimeStatusEvent
from pydmp.exceptions import (
    DMPAreaError,
    DMPInvalidParameterError,
    DMPOutputError,
    DMPZoneError,
)
from pydmp.panel import DMPPanel
from tests.fakes import cast_panel

if TYPE_CHECKING:
    from collections.abc import Coroutine

    from pydmp.panel_sync import DMPPanelSync
    from pydmp.testing import FakePanel

T = TypeVar("T")
EntityClass = type[Area] | type[Zone] | type[Output]
SyncEntityClass = type[AreaSync] | type[ZoneSync] | type[OutputSync]


class _FakePanel:
    """Fake panel exposing the status refresh ``get_state`` uses."""

    def __init__(self) -> None:
        self.updated = False

    async def update_status(self) -> None:
        self.updated = True


class _SyncPanel:
    """Fake sync panel that drives coroutines via the default event loop."""

    def _run(self, coro: Coroutine[object, object, T]) -> T:
        return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Constructor validation / state update / get_state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity_cls", "valid_number", "invalid_number"),
    [
        (Area, 1, 0),
        (Zone, 5, 0),
        (Output, 12, 0),
    ],
)
async def test_entity_constructor_validation_and_state_updates(
    entity_cls: EntityClass,
    valid_number: int,
    invalid_number: int,
) -> None:
    p = cast_panel(_FakePanel())
    with pytest.raises(DMPInvalidParameterError):
        entity_cls(p, invalid_number)
    if entity_cls is Area:
        # Panel prerequisites and limits: up to 32 areas (XR550).
        assert Area(p, 32).number == 32
        with pytest.raises(DMPInvalidParameterError):
            Area(p, 33)

    e = entity_cls(p, valid_number, name="Orig", state="D")
    e.update_state("X", name="Updated")
    assert e.name == "Updated"
    assert e.state == "X"

    if entity_cls is Output:
        # Output has no get_state()/update_status hook; verify its own extra instead.
        assert cast("Output", e).formatted_number == "012"
        return

    # Area and Zone expose get_state(), which triggers panel.update_status().
    raw_panel = _FakePanel()
    p2 = cast_panel(raw_panel)
    e2 = entity_cls(p2, valid_number, name="Orig2")
    await cast("Area | Zone", e2).get_state()
    assert raw_panel.updated is True


# ---------------------------------------------------------------------------
# Sync-wrapper accessor/repr trio
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity_cls", "sync_cls", "class_name"),
    [
        (Area, AreaSync, "AreaSync"),
        (Zone, ZoneSync, "ZoneSync"),
        (Output, OutputSync, "OutputSync"),
    ],
)
def test_entity_sync_accessors_and_repr(
    entity_cls: EntityClass,
    sync_cls: SyncEntityClass,
    class_name: str,
) -> None:
    p = cast_panel(_FakePanel())
    e = entity_cls(p, 2, name="Two", state="D")
    sync_panel = cast("DMPPanelSync", _SyncPanel())
    if sync_cls is AreaSync:
        s: AreaSync | ZoneSync | OutputSync = AreaSync(cast("Area", e), sync_panel)
    elif sync_cls is ZoneSync:
        s = ZoneSync(cast("Zone", e), sync_panel)
    else:
        s = OutputSync(cast("Output", e), sync_panel)
    assert s.number == 2
    assert s.name == "Two"
    assert s.state == "D"
    assert isinstance(repr(s), str)
    assert class_name in repr(s)


# ---------------------------------------------------------------------------
# Area-specific behavior
# ---------------------------------------------------------------------------


async def test_area_arm_disarm_error_paths(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    fake_panel.script("!C01", "-CA")
    fake_panel.script("!O01", "-OA")
    a = Area(connected_panel, 1, name="A1", state="D")

    with pytest.raises(DMPAreaError):
        await a.arm(bypass_faulted=True, force_arm=False, instant=True)

    with pytest.raises(DMPAreaError):
        await a.disarm()


# ---------------------------------------------------------------------------
# Zone-specific behavior: bypass/restore success + NAK cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "reply", "expect_error"),
    [
        ("bypass", "+X", False),
        ("restore", "+Y", False),
        ("bypass", "-XU", True),
        ("restore", "-YU", True),
    ],
)
async def test_zone_bypass_restore(
    fake_panel: FakePanel, connected_panel: DMPPanel, *, action: str, reply: str, expect_error: bool
) -> None:
    fake_panel.script("!X001" if action == "bypass" else "!Y001", reply)
    z = Zone(connected_panel, 1, name="Front", state="N")
    method = getattr(z, action)
    if expect_error:
        with pytest.raises(DMPZoneError):
            await method()
    else:
        await method()


# ---------------------------------------------------------------------------
# Output-specific behavior
# ---------------------------------------------------------------------------


_ON = DMPRealTimeStatusEvent.OUTPUT_ON.value
_OFF = DMPRealTimeStatusEvent.OUTPUT_OFF.value
_PULSE = DMPRealTimeStatusEvent.OUTPUT_PULSE.value


@pytest.mark.parametrize(
    ("action", "before", "after"),
    [
        pytest.param("turn_on", _ON, _OFF, id="on-off"),
        pytest.param("pulse", _PULSE, _ON, id="pulse-on"),
    ],
)
async def test_output_toggle(
    fake_panel: FakePanel, connected_panel: DMPPanel, *, action: str, before: str, after: str
) -> None:
    # toggle() turns an ON output off and anything else (here PULSE) on; each
    # step's state letter and is_on/is_off agree.
    fake_panel.script("!Q002", "+Q")
    fake_panel.script("!Q002", "+Q")
    o = Output(connected_panel, 2, name="Relay")
    for step, state in ((action, before), ("toggle", after)):
        await getattr(o, step)()
        assert (o.state, o.is_on, o.is_off) == (state, state == _ON, state == _OFF)


async def test_output_nak_error(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    fake_panel.script("!Q001P", "-Q")
    o = Output(connected_panel, 1, "R1")
    with pytest.raises(DMPOutputError):
        await o.pulse()


@pytest.mark.parametrize(
    ("mode", "expected_state"),
    [
        ("M", DMPRealTimeStatusEvent.OUTPUT_MOMENTARY.value),
        ("O", DMPRealTimeStatusEvent.OUTPUT_OFF.value),
        ("P", DMPRealTimeStatusEvent.OUTPUT_PULSE.value),
        ("S", DMPRealTimeStatusEvent.OUTPUT_ON.value),
    ],
)
async def test_output_set_mode_mapping(
    fake_panel: FakePanel, connected_panel: DMPPanel, mode: str, expected_state: str
) -> None:
    fake_panel.script(f"!Q001{mode}", "+Q")
    o = Output(connected_panel, 1, "R1")
    await o.set_mode(mode)
    assert o.state == expected_state


# ---------------------------------------------------------------------------
# Integration-style tests (moved as-is)
# ---------------------------------------------------------------------------


async def test_area_basic_states_and_commands(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    for _ in range(2):
        fake_panel.script("!C01", "+C")
    fake_panel.script("!O01", "+O")

    a = Area(connected_panel, 1, name="Main", state="D")
    assert a.is_disarmed
    assert not a.is_armed

    await a.arm(bypass_faulted=False, force_arm=False, instant=None)
    assert a.state == "arming"

    await a.arm(bypass_faulted=True, force_arm=False, instant=True)
    # Still "arming" locally; protocol confirmation comes via status
    assert a.state == "arming"

    await a.disarm()
    assert a.state == "disarming"
    assert [r[6:-1] for r in fake_panel.requests[1:]] == [b"!C01,NNN", b"!C01,YNY", b"!O01"]


async def test_zone_bypass_restore_and_helpers(fake_panel: FakePanel, connected_panel: DMPPanel) -> None:
    fake_panel.script("!X005", "+X")
    fake_panel.script("!Y005", "+Y")

    z = Zone(connected_panel, 5, name="Front", state="N")
    assert z.is_normal
    assert not z.is_open
    assert not z.is_bypassed
    assert z.formatted_number == "005"

    await z.bypass()
    z.update_state("X")
    assert z.is_bypassed
    assert z.has_fault is False

    z.update_state("S")
    assert z.has_fault is True

    await z.restore()
    assert [r[6:-1] for r in fake_panel.requests[1:]] == [b"!X005", b"!Y005"]


# ---------------------------------------------------------------------------
# repr / misc (moved as-is)
# ---------------------------------------------------------------------------


def test_entity_reprs() -> None:
    panel = DMPPanel()
    # Panel repr before connect
    r = repr(panel)
    assert "disconnected" in r

    a = Area(panel, 1, "Main", state="D")
    z = Zone(panel, 2, "Front", state="N")
    o = Output(panel, 3, "Relay")

    assert "Area" in repr(a)
    assert "Zone" in repr(z)
    assert "Output" in repr(o)
