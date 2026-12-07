"""The ``discover`` command of the PyDMP CLI: find panels on the local network over SDDP.

It needs no config file and no panel session (it does not connect), so it is not a ``panel_command``.
"""

import asyncio
import ipaddress
import math
from typing import Final

import click
from rich.table import Table
from rich.text import Text

from .. import DMPError, discover
from .._config import exit_code_for
from ..const.sddp import ALL_INTERFACES, SDDP_PORT
from ._render import Reporter
from ._runner import failure_text


def _target(ctx: click.Context, param: click.Parameter, value: str | None) -> tuple[str, int] | None:
    """Parse ``HOST[:PORT]``; ``None`` keeps the multicast group."""
    del ctx, param
    if value is None:
        return None
    host, colon, port = value.partition(":")
    number = int(port) if port.isdecimal() else (0 if port or colon else SDDP_PORT)
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        number = 0
    if not 0 < number < 65536:  # noqa: PLR2004 - the UDP port range
        raise click.BadParameter("expected IPv4 HOST or HOST:PORT with PORT 1-65535")
    return host, number


def _timeout(ctx: click.Context, param: click.Parameter, value: float) -> float:
    """Refuse ``nan`` and ``inf``, which click's ``float`` accepts (a NaN search would never end)."""
    del ctx, param
    if not math.isfinite(value):
        raise click.BadParameter("expected a finite number of seconds")
    return value


@click.command("discover")
@click.option(
    "--timeout",
    "-t",
    default=3.0,
    show_default=True,
    type=float,
    callback=_timeout,
    help="Seconds to collect replies",
)
@click.option(
    "--bind",
    "-b",
    default=ALL_INTERFACES,
    show_default=True,
    help="Local address to send from (the multicast interface on a multi-homed host)",
)
@click.option(
    "--target",
    callback=_target,
    help="Send the search unicast to HOST[:PORT], an IPv4 address, not the multicast group (unconfirmed on panels)",
)
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
def discover_command(*, timeout: float, bind: str, target: tuple[str, int] | None, as_json: bool) -> None:
    """Find DMP panels on the local network (SDDP: Ethernet panels on the same network segment)."""
    out = Reporter(as_json=as_json)
    search = (
        discover(timeout=timeout, bind=bind) if target is None else discover(timeout=timeout, bind=bind, target=target)
    )
    try:
        panels = asyncio.run(search)
    except DMPError as exc:
        out.fail(exc, exit_code=exit_code_for(exc), text=failure_text(exc))
    if not panels:
        out.done("No panels found", {"panels": []}, style="yellow")
        return
    table = Table(title="DMP panels")
    for header in ("Host", "MAC", "Model", "Type", "Max-Age"):
        table.add_column(header)
    for panel in panels:
        cells = (panel.host, panel.mac, panel.model, panel.sddp_type, str(panel.max_age))
        table.add_row(*map(Text, cells))  # datagram text: never parsed as Rich markup
    out.table(table, "panels", [panel.to_dict() for panel in panels])


COMMANDS: Final[tuple[click.Command, ...]] = (discover_command,)
