"""Status and query commands of the PyDMP CLI: areas, zones and outputs."""

from typing import Final

import click

from .. import DMPPanel
from ..const.strings import AREA_STATUS, OUTPUT_STATUS, ZONE_STATUS
from ._render import Reporter, listing
from ._runner import panel_command


@panel_command("get-areas", progress="Connecting to panel")
async def get_areas(panel: DMPPanel, out: Reporter) -> None:
    """List areas and their state."""
    await panel.update_status()
    areas = await panel.get_areas()
    table = listing("Areas", "State")
    for area in areas:
        state_style = "green" if area.is_disarmed else "red"
        state_text = "Unknown" if area.state is None else AREA_STATUS[area.state]
        table.add_row(str(area.number), area.name, f"[{state_style}]{state_text}[/{state_style}]")
    out.table(table, "areas", [area.to_dict() for area in areas])


@panel_command("get-zones", progress="Connecting to panel")
async def get_zones(panel: DMPPanel, out: Reporter) -> None:
    """List zones and their state."""
    await panel.update_status()
    zones = await panel.get_zones()
    table = listing("Zones", "Code", "State", "Bypassed", "Fault")
    for zone in zones:
        state_style = "green" if zone.is_normal else "red"
        state_text = "Unknown" if zone.state is None else ZONE_STATUS[zone.state]
        table.add_row(
            str(zone.number),
            zone.name,
            zone.state or "",
            f"[{state_style}]{state_text}[/{state_style}]",
            "Y" if zone.is_bypassed else "",
            "Y" if zone.has_fault else "",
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
