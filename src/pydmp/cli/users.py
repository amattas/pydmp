"""User code and profile commands of the PyDMP CLI."""

import asyncio
import json
import logging
from typing import Final

import click
from rich.table import Table

from ._render import _fmt_ddmmyy, console
from ._runner import _make_panel

_LOG = logging.getLogger(__name__)


@click.command("get-users", context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def list_users(ctx: click.Context, as_json: bool) -> None:
    """List panel user codes (decrypted)."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            users = await panel.get_user_codes()
            if not as_json:
                table = Table(title="Users")
                table.add_column("Number", style="cyan")
                table.add_column("Name", style="magenta")
                table.add_column("Code", style="yellow")
                table.add_column("PIN", style="yellow")
                table.add_column("Start", style="yellow")
                table.add_column("End", style="yellow")
                table.add_column("Active", style="yellow")
                table.add_column("Temporary", style="yellow")
                for u in users:
                    table.add_row(
                        u.number,
                        u.name or "",
                        u.code,
                        u.pin,
                        _fmt_ddmmyy(u.start_date),
                        _fmt_ddmmyy(u.end_date),
                        ("Y" if u.active is True else "N" if u.active is False else ""),
                        ("Y" if u.temporary is True else "N" if u.temporary is False else ""),
                    )
                console.print(table)
            else:
                from dataclasses import asdict

                click.echo(json.dumps({"ok": True, "users": [asdict(u) for u in users]}))
        except Exception as e:
            if as_json:
                click.echo(json.dumps({"ok": False, "error": str(e)}))
            else:
                console.print(f"[red]Error: {e}[/red]")
            raise SystemExit(1) from e
        finally:
            await panel.disconnect()

    asyncio.run(run())


@click.command("get-profiles", context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def list_profiles(ctx: click.Context, as_json: bool) -> None:
    """List user profiles."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            profiles = await panel.get_user_profiles()
            if not as_json:
                table = Table(title="Profiles")
                table.add_column("Number", style="cyan")
                table.add_column("Name", style="magenta")
                table.add_column("Output Group", style="yellow")
                table.add_column("Areas", style="yellow")
                table.add_column("Access Areas", style="yellow")
                table.add_column("Menu", style="yellow")
                table.add_column("Rearm", style="yellow")
                for p in profiles:
                    table.add_row(
                        p.number,
                        p.name or "",
                        p.output_group,
                        p.areas_mask,
                        p.access_areas_mask,
                        p.menu_options,
                        p.rearm_delay,
                    )
                console.print(table)
            else:
                from dataclasses import asdict

                click.echo(json.dumps({"ok": True, "profiles": [asdict(p) for p in profiles]}))
        except Exception as e:
            if as_json:
                click.echo(json.dumps({"ok": False, "error": str(e)}))
            else:
                console.print(f"[red]Error: {e}[/red]")
            raise SystemExit(1) from e
        finally:
            await panel.disconnect()

    asyncio.run(run())


@click.command("check-code", context_settings={"help_option_names": ["-h", "--help"]})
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
@click.option("--json", "-j", "as_json", is_flag=True, help="Output JSON instead of text")
@click.pass_context
def check_code_cmd(ctx: click.Context, code: str, include_pin: bool, as_json: bool) -> None:
    """Check if a code or PIN exists in the panel."""
    config = ctx.obj["config"]
    panel_config = config.get("panel", {})

    async def run() -> None:
        panel = _make_panel(panel_config)
        try:
            await panel.connect(panel_config["host"], panel_config["account"], panel_config["remote_key"])
            user = await panel.check_code(code, include_pin=include_pin)
            if not as_json:
                if user:
                    console.print(f"[green]Match[/green]: number={user.number} name={user.name}")
                else:
                    console.print("[red]No match[/red]")
            else:
                from dataclasses import asdict

                click.echo(json.dumps({"ok": True, "found": bool(user), "user": (asdict(user) if user else None)}))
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


COMMANDS: Final[tuple[click.Command, ...]] = (list_users, list_profiles, check_code_cmd)
