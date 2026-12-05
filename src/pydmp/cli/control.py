"""Panel control commands of the PyDMP CLI: arming, zones, outputs and sensor reset."""

from typing import Final

import click

from .. import DMPPanel
from ._render import Reporter
from ._runner import panel_command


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
@click.argument("output", type=int)
@click.argument("action", type=click.Choice(["on", "off", "pulse", "toggle"]))
async def set_output(panel: DMPPanel, out: Reporter, *, output: int, action: str) -> None:
    """Control an output."""
    output_obj = await panel.get_output(output)
    out.progress(f"Setting output {output} to {action}")
    match action:
        case "on":
            await output_obj.turn_on()
        case "off":
            await output_obj.turn_off()
        case "pulse":
            await output_obj.pulse()
        case _:
            await output_obj.toggle()
    out.done(f"Output {output} set to {action}", {"action": "output", "output": output, "mode": action})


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
    sensor_reset,
)
