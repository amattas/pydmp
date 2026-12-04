"""Panel control commands of the PyDMP CLI: arming, zones, outputs and sensor reset."""

import asyncio
import json
import logging
from typing import Final

import click

from ..const.commands import DMPCommand
from ._render import console
from ._runner import _make_panel

_LOG = logging.getLogger(__name__)


@click.command("arm", context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("areas", type=str)
@click.option("--bypass-faulted", "-b", is_flag=True, help="Bypass faulted zones")
@click.option("--force-arm", "-f", is_flag=True, help="Force arm bad zones")
@click.option("-i", "--instant/--no-instant", default=None, help="Remove entry/exit delays")
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def arm_cmd(
    ctx: click.Context,
    areas: str,
    bypass_faulted: bool,
    force_arm: bool,
    instant: bool | None,
    as_json: bool,
) -> None:
    """Arm one or more areas, e.g. "1,2,3"."""
    area_list = [int(a.strip()) for a in areas.split(",") if a.strip()]
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            if not as_json:
                console.print(
                    f"[cyan]Arming areas {area_list} "
                    f"(bypass={bypass_faulted}, force={force_arm}, "
                    f"instant={instant})[/cyan]"
                )
            _LOG.info(
                "CLI: arming areas %s (bypass=%s, force=%s, instant=%s)",
                area_list,
                bypass_faulted,
                force_arm,
                instant,
            )
            await panel.arm_areas(area_list, bypass_faulted=bypass_faulted, force_arm=force_arm, instant=instant)
            if not as_json:
                console.print(f"[green]Areas {area_list} armed[/green]")
            else:
                click.echo(
                    json.dumps(
                        {
                            "ok": True,
                            "action": "arm",
                            "areas": area_list,
                            "bypass_faulted": bypass_faulted,
                            "force_arm": force_arm,
                            "instant": instant,
                        }
                    )
                )
        except Exception as e:
            if as_json:
                click.echo(json.dumps({"ok": False, "error": str(e)}))
            else:
                _LOG.error("CLI command failed: %s", e)
                console.print(f"[red]Error: {e}[/red]")
            raise SystemExit(1) from e
        finally:
            await panel.disconnect()

    asyncio.run(run())


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("area", type=int)
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def disarm(ctx: click.Context, area: int, as_json: bool) -> None:
    """Disarm area."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            if not as_json:
                console.print(f"[cyan]Disarming area {area}[/cyan]")
            _LOG.info("CLI: disarming area %s", area)
            # Avoid status fetch: disarm directly via panel API
            await panel.disarm_areas([area])
            if not as_json:
                console.print(f"[green]Area {area} disarmed[/green]")
            else:
                click.echo(json.dumps({"ok": True, "action": "disarm", "area": area}))
        except Exception as e:
            if as_json:
                click.echo(json.dumps({"ok": False, "error": str(e)}))
            else:
                _LOG.error("CLI command failed: %s", e)
                console.print(f"[red]Error: {e}[/red]")
            raise SystemExit(1) from e
        finally:
            await panel.disconnect()

    asyncio.run(run())


@click.command("set-zone-bypass", context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("zone", type=int)
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def set_zone_bypass(ctx: click.Context, zone: int, as_json: bool) -> None:
    """Bypass a zone."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            if not as_json:
                console.print(f"[cyan]Bypassing zone {zone}[/cyan]")
            _LOG.info("CLI: bypassing zone %s", zone)
            # Send direct command without forcing a status fetch
            resp = await panel._send_command(DMPCommand.BYPASS_ZONE.value, zone=f"{zone:03d}")
            if resp == "NAK":
                protocol = getattr(panel, "_protocol", None)
                detail = (protocol.last_nak_detail if protocol else None) or ""
                reason = ""
                if len(detail) == 2 and detail[1] == "U":
                    reason = " (undefined)"
                msg = f"Panel NAK (-{detail or 'X'}): bypass zone {zone}{reason}"
                if as_json:
                    click.echo(json.dumps({"ok": False, "error": msg}))
                else:
                    _LOG.error("CLI: %s", msg)
                    console.print(f"[red]{msg}[/red]")
                raise SystemExit(1)
            if not as_json:
                console.print(f"[green]Zone {zone} bypassed[/green]")
            else:
                click.echo(json.dumps({"ok": True, "action": "set-zone-bypass", "zone": zone}))
        finally:
            await panel.disconnect()

    asyncio.run(run())


@click.command("set-zone-restore", context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("zone", type=int)
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def set_zone_restore(ctx: click.Context, zone: int, as_json: bool) -> None:
    """Restore (un-bypass) a zone."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            if not as_json:
                console.print(f"[cyan]Restoring zone {zone}[/cyan]")
            _LOG.info("CLI: restoring zone %s", zone)
            # Send direct command without forcing a status fetch
            resp = await panel._send_command(DMPCommand.RESTORE_ZONE.value, zone=f"{zone:03d}")
            if resp == "NAK":
                protocol = getattr(panel, "_protocol", None)
                detail = (protocol.last_nak_detail if protocol else None) or ""
                reason = ""
                if len(detail) == 2 and detail[1] == "U":
                    reason = " (undefined)"
                msg = f"Panel NAK (-{detail or 'Y'}): restore zone {zone}{reason}"
                if as_json:
                    click.echo(json.dumps({"ok": False, "error": msg}))
                else:
                    _LOG.error("CLI: %s", msg)
                    console.print(f"[red]{msg}[/red]")
                raise SystemExit(1)
            if not as_json:
                console.print(f"[green]Zone {zone} restored[/green]")
            else:
                click.echo(json.dumps({"ok": True, "action": "set-zone-restore", "zone": zone}))
        finally:
            await panel.disconnect()

    asyncio.run(run())


@click.command("set-output", context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("output", type=int)
@click.argument("action", type=click.Choice(["on", "off", "pulse", "toggle"]))
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def set_output(ctx: click.Context, output: int, action: str, as_json: bool) -> None:
    """Control an output."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            output_obj = await panel.get_output(output)
            if not as_json:
                console.print(f"[cyan]Setting output {output} to {action}[/cyan]")
            _LOG.info("CLI: set output %s to %s", output, action)

            if action == "on":
                await output_obj.turn_on()
            elif action == "off":
                await output_obj.turn_off()
            elif action == "pulse":
                await output_obj.pulse()
            elif action == "toggle":
                await output_obj.toggle()

            if not as_json:
                console.print(f"[green]Output {output} set to {action}[/green]")
            else:
                click.echo(json.dumps({"ok": True, "action": "output", "output": output, "mode": action}))
        except Exception as e:
            if as_json:
                click.echo(json.dumps({"ok": False, "error": str(e)}))
            else:
                _LOG.error("CLI command failed: %s", e)
                console.print(f"[red]Error: {e}[/red]")
            raise SystemExit(1) from e
        finally:
            await panel.disconnect()

    asyncio.run(run())


# Command object for the deprecated 'output' alias to forward to; the alias
# body can't reference the function directly because its own 'output'
# parameter shadows any same-named module attribute.
_SET_OUTPUT_COMMAND = set_output


# removed: arm-areas (use 'arm')


# removed: disarm-areas (use multiple calls to 'disarm' or add back if needed)


@click.command("sensor-reset", context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def sensor_reset(ctx: click.Context, as_json: bool) -> None:
    """Send sensor reset (!E001)."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            if not as_json:
                console.print("[cyan]Sending sensor reset[/cyan]")
            _LOG.info("CLI: sensor reset")
            await panel.sensor_reset()
            if not as_json:
                console.print("[green]Sensor reset sent[/green]")
            else:
                click.echo(json.dumps({"ok": True, "action": "sensor_reset"}))
        except Exception as e:
            if as_json:
                click.echo(json.dumps({"ok": False, "error": str(e)}))
            else:
                _LOG.error("CLI command failed: %s", e)
                console.print(f"[red]Error: {e}[/red]")
            raise SystemExit(1) from e
        finally:
            await panel.disconnect()

    asyncio.run(run())


@click.command(
    "output",
    context_settings={"help_option_names": ["-h", "--help"]},
    hidden=True,
    deprecated="Use 'set-output' instead.",
)
@click.argument("output", type=int)
@click.argument("action", type=click.Choice(["on", "off", "pulse", "toggle"]))
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def output(ctx: click.Context, output: int, action: str, as_json: bool) -> None:
    """Control an output (deprecated alias for 'set-output')."""
    ctx.forward(_SET_OUTPUT_COMMAND)


# removed: 'outputs' alias; use 'get-outputs'


# (removed duplicate alias commands for set-zone-bypass and set-zone-restore)


COMMANDS: Final[tuple[click.Command, ...]] = (
    arm_cmd,
    disarm,
    set_zone_bypass,
    set_zone_restore,
    set_output,
    sensor_reset,
    output,
)
