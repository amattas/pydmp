"""Panel action commands of the PyDMP CLI: door access, keypad messages, the panel clock and forgive user."""

from datetime import UTC, datetime
from typing import Final

import click

from .. import DMPPanel
from ._render import Reporter
from ._runner import panel_command

_ISO_SECONDS: Final = "%Y-%m-%dT%H:%M:%S"


@panel_command("door-access")
@click.argument("door", type=int)
async def door_access(panel: DMPPanel, out: Reporter, *, door: int) -> None:
    """Grant access at a door (!J<NN>)."""
    out.progress(f"Granting access at door {door}")
    await panel.door_access(door)
    out.done(f"Door {door} access granted", {"action": "door-access", "door": door})


@panel_command("keypad-message")
@click.argument("keypad", type=int)
@click.argument("text", type=str)
async def keypad_message(panel: DMPPanel, out: Reporter, *, keypad: int, text: str) -> None:
    """Show a message on a keypad (!M). TEXT is up to 16 characters; "" clears it."""
    out.progress(f"Sending a message to keypad {keypad}")
    await panel.keypad_message(keypad, text)
    out.done(f"Message sent to keypad {keypad}", {"action": "keypad-message", "keypad": keypad, "text": text})


@panel_command("get-clock")
async def get_clock(panel: DMPPanel, out: Reporter) -> None:
    """Show the panel clock (?EM)."""
    out.details("Panel clock", "clock", (await panel.get_clock()).to_dict())


@panel_command("set-clock")
@click.option(
    "--time",
    "when",
    type=click.DateTime(formats=[_ISO_SECONDS]),
    default=None,
    help="Panel-local wall time, YYYY-MM-DDTHH:MM:SS (default: this host's local time)",
)
@click.option(
    "--offset-code",
    type=int,
    default=None,
    help="zz to send, 0-23; anything but the panel's current code (get-clock) shifts the time written",
)
async def set_clock(panel: DMPPanel, out: Reporter, *, when: datetime | None, offset_code: int | None) -> None:
    """Set the panel clock (!D, hazardous). Needs --allow-hazardous; verify with get-clock."""
    when = when or datetime.now(tz=UTC).astimezone().replace(tzinfo=None)
    shown = f"{when:{_ISO_SECONDS}}"
    out.progress(f"Setting the panel clock to {shown}")
    await panel.set_clock(when, offset_code=offset_code)
    # Report what was sent: the panel always answers +D, and a zz other than its own shifts the time it writes.
    code = "" if offset_code is None else f" with offset code {offset_code}"
    out.done(
        f"Sent !D for {shown}{code}; the panel always answers +D, so check get-clock",
        {"action": "set-clock", "time": shown, "offset_code": offset_code},
    )


@panel_command("forgive-user")
@click.argument("number", type=int)
async def forgive_user(panel: DMPPanel, out: Reporter, *, number: int) -> None:
    """Forgive a user (hazardous: !E009; the firmware reads it as a volatile mask clear)."""
    await panel.forgive_user(number)
    out.done(f"User {number} forgiven", {"action": "forgive-user", "user": number})


COMMANDS: Final[tuple[click.Command, ...]] = (door_access, keypad_message, get_clock, set_clock, forgive_user)
