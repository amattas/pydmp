"""The ``program`` command group of the PyDMP CLI: panel programming pages (read-only)."""

from typing import Final

import click
from rich.table import Table

from .. import DMPPanel
from ._render import Reporter, listing
from ._runner import panel_command

_FLAG: Final = {True: "Y", False: "N"}


def _numbers(numbers: tuple[int, ...]) -> str:
    return ",".join(str(number) for number in numbers)


@click.group("program")
def program() -> None:
    """Zone, area, output, device, output-group, key-fob, holiday and output-option programming (read-only)."""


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


@panel_command("output-groups")
async def output_groups(panel: DMPPanel, out: Reporter) -> None:
    """List output groups that have an output (outputs as sent: 001, Dnn, Gnn, Fnn)."""
    scan = await panel.get_output_groups()
    table = listing("Output groups", "Outputs")
    for group in scan.records:
        table.add_row(f"{group.number:02d}", group.name, ",".join(group.outputs))
    out.table(table, "output_groups", [group.to_dict() for group in scan.records], skipped=scan.skipped)


@panel_command("key-fobs")
async def key_fobs(panel: DMPPanel, out: Reporter) -> None:
    """List programmed key fobs (user, serial, buttons; button codes as sent, see the protocol reference)."""
    scan = await panel.get_key_fobs()
    table = Table(title="Key fobs")
    for header in ("Number", "User", "Serial", "Buttons", "Actions"):
        table.add_column(header)
    for fob in scan.records:
        actions = " ".join(f"{button.position}:{button.action}" for button in fob.buttons)
        user = "" if fob.user_number is None else str(fob.user_number)
        table.add_row(f"{fob.number:03d}", user, fob.serial or "", str(fob.button_count), actions)
    out.table(table, "key_fobs", [fob.to_dict() for fob in scan.records], skipped=scan.skipped)


@panel_command("holidays")
async def holidays(panel: DMPPanel, out: Reporter) -> None:
    """List programmed holiday slots (class and month-day; ?ZH1 and ?ZH2)."""
    scan = await panel.get_holidays()
    table = Table(title="Holidays")
    for header in ("Slot", "Class", "Date (MM-DD)"):
        table.add_column(header)
    for holiday in scan.records:
        table.add_row(f"{holiday.number:02d}", holiday.holiday_class, f"{holiday.month:02d}-{holiday.day:02d}")
    out.table(table, "holidays", [holiday.to_dict() for holiday in scan.records], skipped=scan.skipped)


@panel_command("output-options")
async def output_options(panel: DMPPanel, out: Reporter) -> None:
    """Show the output options: cutoff outputs, saver temperatures and each assigned output (?ZQ)."""
    options = await panel.get_output_options()
    values = options.to_dict()
    assigned = {role: selector for role, selector in options.assignments.to_dict().items() if selector is not None}
    text = {name: str(value) for name, value in values.items() if name != "assignments"} | {
        role: str(selector) for role, selector in assigned.items()
    }
    out.details("Output options", "output_options", values, text=text)


for _command in (zones, areas, outputs, devices, output_groups, key_fobs, holidays, output_options):
    program.add_command(_command)

COMMANDS: Final[tuple[click.Command, ...]] = (program,)
