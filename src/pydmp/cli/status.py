"""Status and query commands of the PyDMP CLI: areas, zones and outputs."""

from collections.abc import Mapping
from typing import Final

import click

from .. import DMPPanel
from ..const.strings import AREA_STATUS, OUTPUT_STATUS, ZONE_STATUS
from ._render import Reporter, listing
from ._runner import panel_command


def _state_text[S: str](names: Mapping[S, str], state: S | None) -> str:
    """The display text of a state; ``Unknown`` before the panel was read."""
    return "Unknown" if state is None else names[state]


def _flag(value: bool) -> str:  # noqa: FBT001 - a table cell for one boolean
    return "Y" if value else ""


@panel_command("get-areas", progress="Connecting to panel")
async def get_areas(panel: DMPPanel, out: Reporter) -> None:
    """List areas, their state and alarm/late flags."""
    await panel.refresh()
    areas = await panel.get_areas()
    table = listing("Areas", "State", "Alarm", "Late")
    for area in areas:
        state_style = "green" if area.is_disarmed else "red"
        state_text = _state_text(AREA_STATUS, area.state)
        table.add_row(
            str(area.number),
            area.name,
            f"[{state_style}]{state_text}[/{state_style}]",
            _flag(area.in_alarm),
            _flag(area.late),
        )
    out.table(table, "areas", [area.to_dict() for area in areas])


@panel_command("get-zones", progress="Connecting to panel")
async def get_zones(panel: DMPPanel, out: Reporter) -> None:
    """List zones and their state."""
    await panel.refresh()
    zones = await panel.get_zones()
    table = listing("Zones", "Code", "State", "Bypassed", "Fault")
    for zone in zones:
        state_style = "green" if zone.is_normal else "red"
        table.add_row(
            str(zone.number),
            zone.name,
            zone.state or "",
            f"[{state_style}]{_state_text(ZONE_STATUS, zone.state)}[/{state_style}]",
            _flag(zone.is_bypassed),
            _flag(zone.has_fault),
        )
    out.table(table, "zones", [zone.to_dict() for zone in zones])


@panel_command("get-outputs")
async def get_outputs(panel: DMPPanel, out: Reporter) -> None:
    """List outputs (1-4) and last-known state."""
    await panel.update_output_status()
    outputs = await panel.get_outputs()
    table = listing("Outputs", "Code", "State")
    for output in outputs:
        code = output.state
        table.add_row(str(output.number), output.name or f"Output {output.number}", code, OUTPUT_STATUS.get(code, code))
    out.table(table, "outputs", [output.to_dict() for output in outputs])


COMMANDS: Final[tuple[click.Command, ...]] = (get_areas, get_zones, get_outputs)
