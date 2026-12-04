"""User code and profile commands of the PyDMP CLI."""

from dataclasses import asdict
from typing import Final

import click
from rich.table import Table

from ..panel import DMPPanel
from ._render import Reporter, fmt_ddmmyy
from ._runner import panel_command

_FLAG: Final[dict[bool | None, str]] = {True: "Y", False: "N", None: ""}


@panel_command("get-users")
async def get_users(panel: DMPPanel, out: Reporter) -> None:
    """List panel user codes (decrypted)."""
    users = await panel.get_user_codes()
    table = Table(title="Users")
    table.add_column("Number", style="cyan")
    table.add_column("Name", style="magenta")
    for header in ("Code", "PIN", "Start", "End", "Active", "Temporary"):
        table.add_column(header, style="yellow")
    for user in users:
        table.add_row(
            user.number,
            user.name or "",
            user.code,
            user.pin,
            fmt_ddmmyy(user.start_date),
            fmt_ddmmyy(user.end_date),
            _FLAG[user.active],
            _FLAG[user.temporary],
        )
    out.table(table, "users", [asdict(user) for user in users])


@panel_command("get-profiles")
async def get_profiles(panel: DMPPanel, out: Reporter) -> None:
    """List user profiles."""
    profiles = await panel.get_user_profiles()
    table = Table(title="Profiles")
    table.add_column("Number", style="cyan")
    table.add_column("Name", style="magenta")
    for header in ("Output Group", "Areas", "Access Areas", "Menu", "Rearm"):
        table.add_column(header, style="yellow")
    for profile in profiles:
        table.add_row(
            profile.number,
            profile.name or "",
            profile.output_group,
            profile.areas_mask,
            profile.access_areas_mask,
            profile.menu_options,
            profile.rearm_delay,
        )
    out.table(table, "profiles", [asdict(profile) for profile in profiles])


@panel_command("check-code")
@click.option(
    "--code",
    type=str,
    prompt=True,
    hide_input=True,
    help="User code or PIN to check (prompted securely if not provided)",
)
@click.option(
    "-p",
    "--include-pin/--no-include-pin",
    default=True,
    show_default=True,
    help="Match PIN as well as code",
)
async def check_code(panel: DMPPanel, out: Reporter, *, code: str, include_pin: bool) -> None:
    """Check if a code or PIN exists in the panel."""
    user = await panel.check_code(code, include_pin=include_pin)
    payload = {"found": user is not None, "user": asdict(user) if user is not None else None}
    if user is None:
        out.done("No match", payload, style="red")
    else:
        out.done(f"Match: number={user.number} name={user.name}", payload)


COMMANDS: Final[tuple[click.Command, ...]] = (get_users, get_profiles, check_code)
