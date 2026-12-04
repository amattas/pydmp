"""Status and query commands of the PyDMP CLI: areas, zones and outputs."""

import asyncio
import json
import logging
from typing import Final

import click
from rich.table import Table

from ..const.strings import AREA_STATUS, OUTPUT_STATUS, ZONE_STATUS
from ._render import console
from ._runner import _make_panel

_LOG = logging.getLogger(__name__)


@click.command("get-outputs", context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def list_outputs(ctx: click.Context, as_json: bool) -> None:
    """List outputs (1-4) and last-known state."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            # Fetch current status
            await panel.update_output_status()
            outputs = await panel.get_outputs()
            if not as_json:
                table = Table(title="Outputs")
                table.add_column("Number", style="cyan")
                table.add_column("Name", style="magenta")
                table.add_column("Code", style="yellow")
                table.add_column("State", style="yellow")
                for o in outputs:
                    code = o.state
                    text = OUTPUT_STATUS.get(code, code)
                    table.add_row(str(o.number), o.name or f"Output {o.number}", code, text)
                console.print(table)
            else:
                click.echo(json.dumps({"ok": True, "outputs": [o.to_dict() for o in outputs]}))
        except Exception as e:
            if as_json:
                click.echo(json.dumps({"ok": False, "error": str(e)}))
            else:
                console.print(f"[red]Error: {e}[/red]")
            raise SystemExit(1) from e
        finally:
            await panel.disconnect()

    asyncio.run(run())


@click.command("get-areas", context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def get_areas_cmd(ctx: click.Context, as_json: bool) -> None:
    """List areas and their state."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            if not as_json:
                console.print("[cyan]Connecting to panel[/cyan]")
            _LOG.info("CLI: get-areas connect")
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            await panel.update_status()
            areas = await panel.get_areas()
            if as_json:
                payload = {"ok": True, "areas": [a.to_dict() for a in areas]}
                click.echo(json.dumps(payload))
                return
            table = Table(title="Areas")
            table.add_column("Number", style="cyan")
            table.add_column("Name", style="magenta")
            table.add_column("State", style="yellow")
            for area in areas:
                state_style = "green" if area.is_disarmed else "red"
                state_text = AREA_STATUS.get(area.state, area.state)
                table.add_row(str(area.number), area.name, f"[{state_style}]{state_text}[/{state_style}]")
            console.print(table)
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


@click.command("get-zones", context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def get_zones_cmd(ctx: click.Context, as_json: bool) -> None:
    """List zones and their state."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            if not as_json:
                console.print("[cyan]Connecting to panel[/cyan]")
            _LOG.info("CLI: get-zones connect")
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            await panel.update_status()
            zones = await panel.get_zones()
            if as_json:
                payload = {"ok": True, "zones": [z.to_dict() for z in zones]}
                click.echo(json.dumps(payload))
                return
            table = Table(title="Zones")
            table.add_column("Number", style="cyan")
            table.add_column("Name", style="magenta")
            table.add_column("Code", style="yellow")
            table.add_column("State", style="yellow")
            table.add_column("Bypassed", style="yellow")
            table.add_column("Fault", style="yellow")
            for zone in zones:
                state_style = "green" if zone.is_normal else "red"
                state_text = ZONE_STATUS.get(zone.state, zone.state)
                bypassed = "Y" if zone.is_bypassed else ""
                fault = "Y" if zone.has_fault else ""
                table.add_row(
                    str(zone.number),
                    zone.name,
                    zone.state,
                    f"[{state_style}]{state_text}[/{state_style}]",
                    bypassed,
                    fault,
                )
            console.print(table)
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


COMMANDS: Final[tuple[click.Command, ...]] = (list_outputs, get_areas_cmd, get_zones_cmd)
