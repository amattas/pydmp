"""User code and profile commands of the PyDMP CLI: listings, check-code and the hazardous writes."""

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Final

import click

from .. import DMPPanel
from ..exceptions import DMPHazardousDisabledError, DMPInvalidParameterError
from ._render import Reporter, listing
from ._runner import panel_command

_FLAG: Final[dict[bool | None, str]] = {True: "Y", False: "N", None: ""}
_PIN_LENGTHS: Final = range(4, 7)  # write_user() takes a PIN that is empty or 4-6 digits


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


def _secret(label: str) -> str:
    """Read a code or PIN at a hidden, confirmed prompt (on stderr, so ``--json`` output stays clean)."""
    value: str = click.prompt(label, hide_input=True, confirmation_prompt=True, err=True)
    return value


def _write_user_secrets(params: Mapping[str, object]) -> Mapping[str, object]:
    """The new code, and the new PIN with ``--pin`` (``None`` keeps the user's)."""
    return {"code": _secret("User code"), "pin": _secret("PIN") if params["change_pin"] else None}


@panel_command("write-user", secrets=_write_user_secrets)
@click.argument("number", type=int)
@click.option("--name", type=str, default=None, help="New name (default: keep)")
@click.option("--profile", "profiles", type=int, multiple=True, help="Profile number, repeatable (default: keep)")
@click.option(
    "--pin",
    "change_pin",
    is_flag=True,
    help="Also prompt for a new PIN (hidden, confirmed); the panel may store another PIN or none",
)
async def write_user(  # noqa: PLR0913 - one keyword per click option, plus the prompted code and PIN
    panel: DMPPanel,
    out: Reporter,
    *,
    number: int,
    name: str | None,
    profiles: tuple[int, ...],
    change_pin: bool,
    code: str = "",
    pin: str | None = None,
) -> None:
    """Change an existing user's code (prompted, hidden and confirmed; hazardous: !P=).

    Every other field is kept unless given; a PIN that is not 4-6 digits cannot be kept, so it needs ``--pin``. The
    code and PIN are never taken from the command line. Both are typed before the panel is contacted.
    """
    del change_pin  # read by the prompt
    if not panel.allow_hazardous:
        raise DMPHazardousDisabledError("write_user")  # before any read
    current = next((user for user in await panel.get_user_codes() if user.number == number), None)
    if current is None:
        raise DMPInvalidParameterError("write-user: no such user (only existing users can be changed)")
    name = current.name if name is None else name
    if pin is None:
        if current.pin and len(current.pin) not in _PIN_LENGTHS:
            raise DMPInvalidParameterError("write-user: the user's PIN cannot be kept (not 4-6 digits); give --pin")
        pin = current.pin
    await panel.write_user(replace(current, code=code, pin=pin, name=name, profiles=profiles or current.profiles))
    out.done(f"User {number} written", {"action": "write-user", "user": number})


@panel_command("delete-user")
@click.argument("number", type=int)
async def delete_user(panel: DMPPanel, out: Reporter, *, number: int) -> None:
    """Delete a user: clear its code, PIN, profiles and name (hazardous: !P=)."""
    await panel.delete_user(number)
    out.done(f"User {number} deleted", {"action": "delete-user", "user": number})


def _areas(ctx: click.Context, param: click.Parameter, text: str | None) -> tuple[int, ...] | None:
    """Parse ``1,2,5`` as area numbers before any panel is contacted; ``""`` for none, ``None`` to keep.

    Raises:
        click.BadParameter: An item is not an integer.
    """
    del ctx, param
    if text is None:
        return None
    try:
        return tuple(int(area) for area in text.split(",") if area.strip())
    except ValueError:
        raise click.BadParameter(f"not a comma-separated list of area numbers: {text!r}") from None


@panel_command("write-profile")
@click.argument("number", type=int)
@click.option("--name", type=str, default=None, help="New name (default: keep)")
@click.option(
    "--arm-areas", "arm", callback=_areas, default=None, help='Arm/disarm areas, e.g. 1,2 ("" for none; default: keep)'
)
@click.option(
    "--access-areas",
    "access",
    callback=_areas,
    default=None,
    help='Access areas, e.g. 1,2 ("" for none; default: keep)',
)
@click.option("--output-group", type=int, default=None, help="Output group 0-20 (default: keep)")
async def write_profile(  # noqa: PLR0913 - one keyword per click option
    panel: DMPPanel,
    out: Reporter,
    *,
    number: int,
    name: str | None,
    arm: tuple[int, ...] | None,
    access: tuple[int, ...] | None,
    output_group: int | None,
) -> None:
    """Change an existing profile's name, areas or output group (hazardous: !U).

    Schedule and private-door cells are written packed first; a profile left with no areas, menu options or audit
    days is cleared by the panel.
    """
    if not panel.allow_hazardous:
        raise DMPHazardousDisabledError("write_profile")  # before any read
    current = next((profile for profile in await panel.get_user_profiles() if profile.number == number), None)
    if current is None:
        raise DMPInvalidParameterError("write-profile: no such profile (only existing profiles can be changed)")
    profile = replace(
        current,
        name=current.name if name is None else name,
        arm_disarm_areas=current.arm_disarm_areas if arm is None else arm,
        access_areas=current.access_areas if access is None else access,
        output_group=current.output_group if output_group is None else output_group,
    )
    await panel.write_profile(profile)
    out.done(f"Profile {number} written", {"action": "write-profile", "profile": number})


COMMANDS: Final[tuple[click.Command, ...]] = (
    get_users,
    get_profiles,
    check_code,
    write_user,
    delete_user,
    write_profile,
)
