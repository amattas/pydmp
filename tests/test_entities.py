from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from pydmp import Area, Output, Zone
from pydmp.const.events import DMPRealTimeStatusEvent
from pydmp.exceptions import (
    DMPInvalidParameterError,
)
from pydmp.model.state import AreaState, ZoneState
from pydmp.panel import DMPPanel
from tests.fakes import cast_panel

if TYPE_CHECKING:
    from pydmp.testing import FakePanel

EntityClass = type[Area] | type[Zone] | type[Output]


class _FakePanel:
    """Fake panel exposing the status refresh ``get_state`` uses."""

    def __init__(self) -> None:
        self.refreshed = False

    async def refresh(self) -> None:
        self.refreshed = True


# ---------------------------------------------------------------------------
# Constructor validation / state update / get_state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity_cls", "valid_number", "invalid_number", "letter", "state", "initial"),
    [
        # Areas ?WA<aa> / Zones ?WB: the wire letter becomes the state enum; nothing is read yet.
        (Area, 1, 0, "A", AreaState.ARMED, None),
        (Zone, 5, 0, "X", ZoneState.BYPASSED, None),
        (Output, 12, 0, "X", "X", "unknown"),
    ],
)
async def test_entity_constructor_validation_and_state_updates(
    entity_cls: EntityClass,
    valid_number: int,
    invalid_number: int,
    *,
    letter: str,
    state: str,
    initial: str | None,
) -> None:
    p = cast_panel(_FakePanel())
    with pytest.raises(DMPInvalidParameterError):
        entity_cls(p, invalid_number)
    if entity_cls is Area:
        # Panel prerequisites and limits: up to 32 areas (XR550).
        assert Area(p, 32).number == 32
        with pytest.raises(DMPInvalidParameterError):
            Area(p, 33)

    assert entity_cls(p, valid_number).state == initial
    e = entity_cls(p, valid_number, name="Orig")
    e.update_state(letter, name="Updated")
    assert (e.name, e.state) == ("Updated", state)

    if entity_cls is Output:
        # Output has no get_state()/refresh hook; verify its own extra instead.
        assert cast("Output", e).formatted_number == "012"
        return

    # Area and Zone refuse a letter the panel never sends, and get_state() triggers panel.refresh().
    with pytest.raises(DMPInvalidParameterError):
        e.update_state("Q")
    raw_panel = _FakePanel()
    e2 = entity_cls(cast_panel(raw_panel), valid_number, name="Orig2")
    await cast("Area | Zone", e2).get_state()
    assert raw_panel.refreshed is True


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
