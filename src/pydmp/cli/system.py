"""The ``system`` command group of the PyDMP CLI: panel identity, system status and inventory."""

from collections.abc import Mapping
from typing import Final

import click

from .. import DMPPanel, SystemItemState
from ._render import Reporter
from ._runner import panel_command

_ITEM_LABELS: Final = (
    ("telephone_line_1", "Telephone line 1"),
    ("ac_power", "AC power"),
    ("battery", "Battery"),
    ("tamper", "Tamper"),
    ("printer", "Printer"),
    ("wireless", "Wireless"),
    ("telephone_line_2", "Telephone line 2"),
)
"""``?WS`` items in reply order (docs/protocol.md "System status ``?WS``")."""
_STATE_TEXT: Final[Mapping[SystemItemState | None, str]] = {
    SystemItemState.NORMAL: "Normal",
    SystemItemState.TROUBLE: "Trouble",
    None: "Not used",
}


@click.group("system")
def system() -> None:
    """Panel identity, system status and inventory."""


@panel_command("identity")
async def identity(panel: DMPPanel, out: Reporter) -> None:
    """Show the MAC, serial, model, firmware level and build date read at connect."""
    out.details("Panel identity", "identity", panel.identity.to_dict())


@panel_command("status")
async def status(panel: DMPPanel, out: Reporter) -> None:
    """Show the system items: telephone lines, AC power, battery, tamper, printer, wireless."""
    items = await panel.get_system_status()
    text = {label: _STATE_TEXT[getattr(items, name)] for name, label in _ITEM_LABELS}
    out.details("System status", "system", items.to_dict(), text=text)


@panel_command("inventory")
async def inventory(panel: DMPPanel, out: Reporter) -> None:
    """Show the counts of programmed areas, zones and users (slow: the panel scans every user slot)."""
    out.details("Inventory", "inventory", (await panel.get_inventory()).to_dict())


for _command in (identity, status, inventory):
    system.add_command(_command)

COMMANDS: Final[tuple[click.Command, ...]] = (system,)
