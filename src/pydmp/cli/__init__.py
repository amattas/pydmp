"""Command-line interface for PyDMP."""

import logging
import sys
from pathlib import Path

try:
    import click
    import yaml  # noqa: F401
    from rich.console import Console  # noqa: F401
    from rich.table import Table  # noqa: F401
except ImportError:
    print("CLI dependencies not installed. Install with: pip install pydmp[cli]")
    sys.exit(1)

from .. import __version__
from . import control, events, status, users
from ._config import load_config
from ._render import SectionedGroup

_LOG = logging.getLogger(__name__)


@click.group(
    cls=SectionedGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
    sections=[
        ("Panel Control", ["arm", "disarm", "sensor-reset"]),
        (
            "Status & Query",
            ["get-areas", "get-zones", "get-outputs", "get-users", "get-profiles", "check-code"],
        ),
        ("Zones", ["set-zone-bypass", "set-zone-restore"]),
        ("Outputs", ["set-output"]),
        ("Realtime", ["listen"]),
    ],
)
@click.version_option(__version__, "-v", "--version")
@click.option(
    "--config",
    "-c",
    # Do not require the file to exist so commands like 'listen'
    # can run without a config present (tests/CI environments).
    type=click.Path(path_type=Path),
    default="config.yaml",
    help="Configuration file path",
)
@click.option("--quiet", "-q", is_flag=True, help="Reduce output (WARNING)")
@click.option("--debug", "-d", is_flag=True, help="Enable debug logging (overrides other flags)")
@click.pass_context
def cli(ctx: click.Context, config: Path, quiet: bool, debug: bool) -> None:
    """PyDMP - Control DMP alarm panels from command line."""
    # Setup logging
    level = logging.INFO
    if quiet:
        level = logging.WARNING
    if debug:
        level = logging.DEBUG
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _LOG.debug("CLI initialized (debug=%s, quiet=%s)", debug, quiet)

    # Load config
    ctx.ensure_object(dict)
    ctx.obj["config"] = load_config(config) if config.exists() else {}
    ctx.obj["debug"] = debug


# removed: get-status (use get-areas and get-zones)

for _module in (control, users, status, events):
    for _command in _module.COMMANDS:
        cli.add_command(_command)


# (removed legacy arm command with away/stay modes)
def main() -> None:
    """CLI entry point."""
    cli(obj={})


if __name__ == "__main__":
    main()
