"""The ``program`` command group of the PyDMP CLI: zone, area, output and device programming (read-only)."""

from typing import Final

import click

from .. import DMPPanel
from ._render import Reporter, listing
from ._runner import panel_command

_FLAG: Final = {True: "Y", False: "N"}


def _numbers(numbers: tuple[int, ...]) -> str:
    return ",".join(str(number) for number in numbers)


@click.group("program")
def program() -> None:
    """Zone, area, output and device programming (read-only programming pages)."""


@panel_command("zones")
async def zones(panel: DMPPanel, out: Reporter) -> None:
    """List programmed zones with their type (one round trip per 2 zones)."""
    scan = await panel.get_zone_programming()
    table = listing("Zone programming", "Type", "Area", "Armed Areas", "Wireless", "Serial")
    for zone in scan.records:
        armed = _numbers(zone.armed_areas)
        table.add_row(
            f"{zone.number:03d}",
            zone.name,
            zone.zone_type.name,
            str(zone.area),
            armed,
            _FLAG[zone.wireless],
            zone.wireless_serial,
        )
    out.table(table, "zones", [zone.to_dict() for zone in scan.records], skipped=scan.skipped)


@panel_command("areas")
async def areas(panel: DMPPanel, out: Reporter) -> None:
    """List programmed areas (account numbers only with --show-secrets)."""
    scan = await panel.get_area_programming()
    table = listing("Area programming", "Bad Zones", "Dual Authority", "Late/Arm Delay")
    for area in scan.records:
        dual = "" if area.dual_authority is None else area.dual_authority.name
        table.add_row(f"{area.number:02d}", area.name, area.bad_zones.name, dual, str(area.late_arm_delay))
    rows = [area.to_dict(include_secrets=out.show_secrets) for area in scan.records]
    out.table(table, "areas", rows, skipped=scan.skipped)


@panel_command("outputs")
async def outputs(panel: DMPPanel, out: Reporter) -> None:
    """List output programming (walk inferred from firmware, [bench] open item 7; see the protocol reference)."""
    scan = await panel.get_output_programming()
    table = listing("Output programming", "Serial")
    for output in scan.records:
        table.add_row(f"{output.number:03d}", output.name, output.serial)
    out.table(table, "outputs", [output.to_dict() for output in scan.records], skipped=scan.skipped)


@panel_command("devices")
async def devices(panel: DMPPanel, out: Reporter) -> None:
    """List programmed devices (doors and keypads)."""
    scan = await panel.get_device_programming()
    table = listing("Device programming", "Access Areas", "Egress Areas", "Serial")
    for device in scan.records:
        access, egress = _numbers(device.access_areas), _numbers(device.egress_areas)
        table.add_row(f"{device.number:02d}", device.name, access, egress, device.serial)
    out.table(table, "devices", [device.to_dict() for device in scan.records], skipped=scan.skipped)


for _command in (zones, areas, outputs, devices):
    program.add_command(_command)

COMMANDS: Final[tuple[click.Command, ...]] = (program,)
