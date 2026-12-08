"""User code and profile commands of the PyDMP CLI."""

from collections.abc import Iterable
from typing import Final

import click

from .. import DMPPanel
from ._render import Reporter, listing
from ._runner import panel_command

_FLAG: Final[dict[bool | None, str]] = {True: "Y", False: "N", None: ""}


def _numbers(numbers: Iterable[int] | None) -> str:
    """Comma-separated numbers; empty for none (or a field the panel's firmware does not send)."""
    return ",".join(str(number) for number in numbers or ())


@panel_command("get-users")
async def get_users(panel: DMPPanel, out: Reporter) -> None:
    """List panel user codes (deobfuscated; codes and PINs read **** unless --show-secrets)."""
    users = [out.reveal(user) for user in await panel.get_user_codes()]
    table = listing(
        "Users",
        "Code",
        "PIN",
        "Profiles",
        "Expires",
        "Starts",
        "Active",
        "Locks",
        "Temporary",
    )
    for user in users:
        table.add_row(
            f"{user.number:04d}",
            user.name,
            user.code,
            user.pin,
            _numbers(user.profiles),
            user.expiration_date or "",
            user.start_date or "",
            _FLAG[user.active],
            _FLAG[user.send_code_to_locks],
            _FLAG[user.temporary],
        )
    out.table(table, "users", [user.to_dict(include_secrets=True) for user in users])


@panel_command("get-profiles")
async def get_profiles(panel: DMPPanel, out: Reporter) -> None:
    """List user profiles."""
    profiles = await panel.get_user_profiles()
    table = listing(
        "Profiles",
        "Areas",
        "Access Areas",
        "Output Group",
        "Menu",
        "Schedules",
        "Rearm",
        "Audit",
        "Doors",
    )
    for profile in profiles:
        table.add_row(
            f"{profile.number:03d}",
            profile.name,
            _numbers(profile.arm_disarm_areas),
            _numbers(profile.access_areas),
            str(profile.output_group),
            " ".join(f"{option:02X}" for option in profile.menu_options),
            _numbers(profile.schedules),
            str(profile.rearm_delay),
            "" if profile.inactive_audit_days is None else str(profile.inactive_audit_days),
            _numbers(profile.private_doors),
        )
    out.table(table, "profiles", [profile.to_dict() for profile in profiles])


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
    found = await panel.check_code(code, include_pin=include_pin)
    user = None if found is None else out.reveal(found)
    payload = {
        "found": user is not None,
        "user": user.to_dict(include_secrets=True) if user is not None else None,
    }
    if user is None:
        out.done("No match", payload, style="red")
    else:
        out.done(f"Match: number={user.number} name={user.name}", payload)


COMMANDS: Final[tuple[click.Command, ...]] = (get_users, get_profiles, check_code)
