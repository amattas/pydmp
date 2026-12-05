"""User code and profile commands of the PyDMP CLI."""

from dataclasses import asdict
from typing import Final

import click

from .. import DMPPanel
from ._render import Reporter, fmt_ddmmyy, listing
from ._runner import panel_command

_FLAG: Final[dict[bool | None, str]] = {True: "Y", False: "N", None: ""}


def _numbers(numbers: tuple[int, ...]) -> str:
    return ",".join(str(number) for number in numbers)


@panel_command("get-users")
async def get_users(panel: DMPPanel, out: Reporter) -> None:
    """List panel user codes (decrypted)."""
    users = await panel.get_user_codes()
    table = listing("Users", "Code", "PIN", "Start", "End", "Active", "Temporary")
    for user in users:
        table.add_row(
            f"{user.number:04d}",
            user.name or "",
            user.code,
            user.pin,
            fmt_ddmmyy(user.start_date),
            fmt_ddmmyy(user.expiration_date),
            _FLAG[user.active],
            _FLAG[user.temporary],
        )
    out.table(table, "users", [asdict(user) for user in users])


@panel_command("get-profiles")
async def get_profiles(panel: DMPPanel, out: Reporter) -> None:
    """List user profiles."""
    profiles = await panel.get_user_profiles()
    table = listing("Profiles", "Output Group", "Areas", "Access Areas", "Menu", "Rearm")
    for profile in profiles:
        table.add_row(
            f"{profile.number:03d}",
            profile.name or "",
            str(profile.output_group),
            _numbers(profile.arm_disarm_areas),
            _numbers(profile.access_areas),
            " ".join(f"{option:02X}" for option in profile.menu_options),
            str(profile.rearm_delay),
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
