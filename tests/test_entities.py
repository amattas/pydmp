from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from pydmp import Area, Output, Zone
from pydmp.exceptions import (
    DMPInvalidParameterError,
)
from pydmp.model.state import AreaState, OutputState, ZoneState
from pydmp.panel import DMPPanel
from tests.fakes import cast_panel

if TYPE_CHECKING:
    from pydmp.testing import FakePanel

EntityClass = type[Area] | type[Zone] | type[Output]


class _FakePanel:
    """Fake panel exposing the status read ``get_state`` uses."""

    def __init__(self) -> None:
        self.reads: list[bool] = []

    async def _read(self, *, outputs: bool) -> None:
        self.reads.append(outputs)


# ---------------------------------------------------------------------------
# Constructor validation / state update / get_state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity_cls", "valid_number", "invalid_number", "letter", "state", "initial"),
    [
        # Areas ?WA<aa> / Zones ?WB: the wire letter becomes the state enum; nothing is read yet.
        (Area, 1, 0, "A", AreaState.ARMED, None),
        (Zone, 5, 0, "X", ZoneState.BYPASSED, None),
        (Output, 12, 0, "S", OutputState.STEADY, None),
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

    # All three refuse a letter the panel never sends.
    with pytest.raises(DMPInvalidParameterError):
        e.update_state("Q")
    if entity_cls is Output:
        # Output has no get_state()/refresh hook; verify its selector instead (Outputs !Q: 3 digits).
        assert (cast("Output", e).selector, cast("Output", e).number) == ("012", 12)
        return

    # get_state() reads areas and zones once, the 1.x update_status() scope: no ?WQ walk.
    raw_panel = _FakePanel()
    e2 = entity_cls(cast_panel(raw_panel), valid_number, name="Orig2")
    await cast("Area | Zone", e2).get_state()
    assert raw_panel.reads == [False]


# ---------------------------------------------------------------------------
# Output-specific behavior
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # toggle(): OFF turns on (steady); an active state (S, P, T, W) turns off; is_on/is_off agree.
        pytest.param(OutputState.STEADY, OutputState.OFF, id="steady-off"),
        pytest.param(OutputState.PULSE, OutputState.OFF, id="pulse-off"),
        pytest.param(OutputState.WINK, OutputState.OFF, id="wink-off"),
        pytest.param(OutputState.OFF, OutputState.STEADY, id="off-steady"),
        # Unknown (never read) or a panic state: refused before anything is sent.
        pytest.param(None, DMPInvalidParameterError, id="none-raises"),
        pytest.param(
            OutputState.PANIC_ALARM, DMPInvalidParameterError, id="panic_alarm-raises"
        ),
    ],
)
async def test_output_toggle(
    fake_panel: FakePanel,
    connected_panel: DMPPanel,
    *,
    before: OutputState | None,
    after: OutputState | type[Exception],
) -> None:
    fake_panel.script("!Q001", "+Q")
    o = Output(connected_panel, 1, name="Relay", state=before)
    if not isinstance(after, OutputState):
        with pytest.raises(after):
            await o.toggle()
        assert (fake_panel.requests[1:], o.state) == ((), before)
        return
    await o.toggle()
    assert fake_panel.requests[1:] == (f"@    1!Q001{after.value}\r".encode(),)
    assert (o.state, o.is_on, o.is_off) == (
        after,
        after is OutputState.STEADY,
        after is OutputState.OFF,
    )


@pytest.mark.parametrize(
    ("mode", "expected_state", "call"),
    [
        # Outputs !Q modes; the state is the ?WQ read-back letter, so momentary reads back O. The helpers
        # (turn_off, pulse, turn_on, temporal) send their mode.
        (OutputState.MOMENTARY, OutputState.OFF, None),
        (OutputState.OFF, OutputState.OFF, "turn_off"),
        (OutputState.PULSE, OutputState.PULSE, "pulse"),
        (OutputState.STEADY, OutputState.STEADY, "turn_on"),
        (OutputState.TEMPORAL, OutputState.TEMPORAL, "temporal"),
    ],
)
async def test_output_set_mode_mapping(
    fake_panel: FakePanel,
    connected_panel: DMPPanel,
    *,
    mode: OutputState,
    expected_state: OutputState,
    call: str | None,
) -> None:
    fake_panel.script(f"!Q001{mode.value}", "+Q")
    o = Output(connected_panel, 1, "R1")
    await (getattr(o, call)() if call else o.set_mode(mode))
    assert fake_panel.requests[1:] == (f"@    1!Q001{mode.value}\r".encode(),)
    assert o.state is expected_state
    # is_on covers every active read-back letter (S, P, T); to_dict() rows carry the letter.
    assert o.to_dict() == {
        "selector": "001",
        "number": 1,
        "name": "R1",
        "state": expected_state.value,
        "is_on": expected_state is not OutputState.OFF,
        "is_off": expected_state is OutputState.OFF,
    }


# ---------------------------------------------------------------------------
# Integration-style tests (moved as-is)
# ---------------------------------------------------------------------------


def test_zone_helpers() -> None:
    # The Zone.bypass()/restore() wire bytes are rows of test_command_outcomes (zone-bypass-ack/restore-ack).
    z = Zone(cast_panel(_FakePanel()), 5, name="Front", state="N")
    assert z.is_normal
    assert not z.is_open
    assert not z.is_bypassed
    assert z.formatted_number == "005"

    z.update_state("X")
    assert z.is_bypassed
    assert z.has_fault is False

    z.update_state("S")
    assert z.has_fault is True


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
