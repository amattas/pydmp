"""Panel control commands of the PyDMP CLI: arming, zones, outputs, alarm silence and sensor reset."""

from typing import Final

import click

from .. import DMPPanel
from ..exceptions import DMPInvalidParameterError
from ..model.state import OutputState
from ._render import Reporter
from ._runner import panel_command

_OUTPUT_MODES: Final = {
    "on": OutputState.STEADY,
    "off": OutputState.OFF,
    "pulse": OutputState.PULSE,
    "momentary": OutputState.MOMENTARY,
    "temporal": OutputState.TEMPORAL,
}
"""``set-output`` actions that send one ``!Q`` mode; ``toggle`` reads the outputs first."""


def _parse_areas(ctx: click.Context, param: click.Parameter, value: str) -> list[int]:
    """Parse ``AREAS`` (``"1,2,3"``; empty items are skipped) before any panel is contacted.

    Raises:
        click.BadParameter: An item is not an integer.
    """
    del ctx, param
    try:
        return [int(item) for item in value.split(",") if item.strip()]
    except ValueError:
        raise click.BadParameter(f"not a comma-separated list of area numbers: {value!r}") from None


def _parse_selector(ctx: click.Context, param: click.Parameter, value: str) -> str:
    """Normalise ``OUTPUT`` (``1``, ``001``, ``D01``, ``F05``) to its selector before any panel is contacted.

    Raises:
        click.BadParameter: The value is not an output selector (``000``, ``F21`` and ``Z01`` among them).
    """
    del ctx, param
    try:
        # An unconnected panel's handle lookup applies the library's selector rules; nothing is sent.
        return DMPPanel().output(int(value) if value.isascii() and value.isdigit() else value).selector
    except DMPInvalidParameterError as exc:
        raise click.BadParameter(str(exc)) from None


@panel_command("arm")
@click.argument("areas", type=str, callback=_parse_areas)
@click.option("--bypass-faulted", "-b", is_flag=True, help="Bypass faulted zones")
@click.option("--force-arm", "-f", is_flag=True, help="Force arm bad zones")
@click.option("-i", "--instant/--no-instant", default=None, help="Remove entry/exit delays")
async def arm(
    panel: DMPPanel, out: Reporter, *, areas: list[int], bypass_faulted: bool, force_arm: bool, instant: bool | None
) -> None:
    """Arm one or more areas, e.g. "1,2,3"."""
    out.progress(f"Arming areas {areas} (bypass={bypass_faulted}, force={force_arm}, instant={instant})")
    await panel.arm_areas(areas, bypass_faulted=bypass_faulted, force_arm=force_arm, instant=instant)
    payload = {
        "action": "arm",
        "areas": areas,
        "bypass_faulted": bypass_faulted,
        "force_arm": force_arm,
        "instant": instant,
    }
    out.done(f"Areas {areas} armed", payload)


@panel_command("disarm")
@click.argument("areas", type=str, callback=_parse_areas)
async def disarm(panel: DMPPanel, out: Reporter, *, areas: list[int]) -> None:
    """Disarm one or more areas, e.g. "1,2"."""
    out.progress(f"Disarming areas {areas}")
    await panel.disarm_areas(areas)
    out.done(f"Areas {areas} disarmed", {"action": "disarm", "areas": areas})


@panel_command("set-zone-bypass")
@click.argument("zone", type=int)
async def set_zone_bypass(panel: DMPPanel, out: Reporter, *, zone: int) -> None:
    """Bypass a zone."""
    out.progress(f"Bypassing zone {zone}")
    await panel.bypass_zone(zone)
    out.done(f"Zone {zone} bypassed", {"action": "set-zone-bypass", "zone": zone})


@panel_command("set-zone-restore")
@click.argument("zone", type=int)
async def set_zone_restore(panel: DMPPanel, out: Reporter, *, zone: int) -> None:
    """Restore (un-bypass) a zone."""
    out.progress(f"Restoring zone {zone}")
    await panel.restore_zone(zone)
    out.done(f"Zone {zone} restored", {"action": "set-zone-restore", "zone": zone})


@panel_command("set-output")
@click.argument("output", type=str, callback=_parse_selector)
@click.argument("action", type=click.Choice([*_OUTPUT_MODES, "toggle"]))
async def set_output(panel: DMPPanel, out: Reporter, *, output: str, action: str) -> None:
    """Control an output: a number (1, 001), a door (D01) or a favorite (F05)."""
    handle = panel.output(output)
    out.progress(f"Setting output {handle.selector} to {action}")
    if action == "toggle":
        await panel.get_outputs()  # toggle needs the state the panel reads back
        await handle.toggle()
    else:
        await handle.set_mode(_OUTPUT_MODES[action])
    payload = {"action": "output", "output": handle.selector, "mode": action}
    out.done(f"Output {handle.selector} set to {action}", payload)


@panel_command("silence-alarm")
async def silence_alarm(panel: DMPPanel, out: Reporter) -> None:
    """Silence the alarm (!Q000O; unconfirmed, docs/protocol.md open item 6)."""
    out.progress("Silencing the alarm")
    await panel.silence_alarm()
    out.done("Alarm silenced", {"action": "silence-alarm"})


@panel_command("sensor-reset")
async def sensor_reset(panel: DMPPanel, out: Reporter) -> None:
    """Send sensor reset (!E001)."""
    out.progress("Sending sensor reset")
    await panel.sensor_reset()
    out.done("Sensor reset sent", {"action": "sensor_reset"})


COMMANDS: Final[tuple[click.Command, ...]] = (
    arm,
    disarm,
    set_zone_bypass,
    set_zone_restore,
    set_output,
    silence_alarm,
    sensor_reset,
)
