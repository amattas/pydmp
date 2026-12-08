"""Command-line interface for PyDMP (``pip install pydmp[cli]``): the ``pydmp`` group and its entry point."""

import logging
import sys
from pathlib import Path
from typing import Final

from .. import __version__

_CLI_DEPENDENCIES: Final = frozenset({"click", "rich", "yaml"})

try:
    import click

    from .._config import ConfigError, ConfigNotFoundError, load_settings
    from . import actions, control, discover, events, mqtt, program, status, system, users
    from ._render import SectionedGroup
    from ._runner import CliState
except ImportError as exc:
    if (exc.name or "").partition(".")[0] not in _CLI_DEPENDENCIES:
        raise
    sys.stderr.write("CLI dependencies not installed. Install with: pip install pydmp[cli]\n")
    raise SystemExit(1) from None

_LOG = logging.getLogger(__name__)


class _PydmpGroup(SectionedGroup):
    sections = (
        ("Panel Control", ("arm", "disarm", "sensor-reset")),
        (
            "Status & Query",
            ("get-areas", "get-zones", "get-outputs", "get-users", "get-profiles", "check-code", "event-history"),
        ),
        ("User Writes (hazardous)", ("write-user", "delete-user", "write-profile", "forgive-user")),
        ("Zones", ("set-zone-bypass", "set-zone-restore")),
        ("Outputs", ("set-output", "silence-alarm")),
        ("Doors, Keypads & Clock", ("door-access", "keypad-message", "get-clock", "set-clock")),
        ("Realtime", ("listen", "mqtt")),
        ("System", ("system",)),
        ("Programming", ("program",)),
        ("Discovery", ("discover",)),
    )


@click.group(cls=_PydmpGroup, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, "-v", "--version")
@click.option(
    "--config",
    "-c",
    # Not required to exist: 'listen' and 'discover' run without a config file ('mqtt' reports it itself).
    type=click.Path(path_type=Path),
    default="config.yaml",
    help="Configuration file path",
)
@click.option("--quiet", "-q", is_flag=True, help="Reduce output (WARNING)")
@click.option("--debug", "-d", is_flag=True, help="Enable debug logging (overrides other flags)")
@click.option("--allow-hazardous", is_flag=True, help="Allow hazardous commands (see the Safety guide)")
@click.option(
    "--show-secrets",
    is_flag=True,
    help="Show user codes, PINs and area account numbers (masked or left out by default)",
)
@click.pass_context
def cli(
    ctx: click.Context, *, config: Path, quiet: bool, debug: bool, allow_hazardous: bool, show_secrets: bool
) -> None:
    """PyDMP - Control DMP alarm panels from command line."""
    level = logging.DEBUG if debug else logging.WARNING if quiet else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _LOG.debug("CLI initialized (debug=%s, quiet=%s)", debug, quiet)
    # A missing or invalid file is fine here: 'listen' and 'discover' need none; panel verbs report it.
    settings, error = None, None
    try:
        settings = load_settings(config)
    except ConfigNotFoundError:
        pass
    except ConfigError as exc:
        error = exc
    ctx.obj = CliState(
        config_path=config,
        settings=settings,
        settings_error=error,
        allow_hazardous=allow_hazardous,
        show_secrets=show_secrets,
    )


for _command in (
    *control.COMMANDS,
    *actions.COMMANDS,
    *status.COMMANDS,
    *users.COMMANDS,
    *events.COMMANDS,
    *mqtt.COMMANDS,
    *system.COMMANDS,
    *program.COMMANDS,
    *discover.COMMANDS,
):
    cli.add_command(_command)


def main() -> None:
    """Run the ``pydmp`` command line (console-script entry point)."""
    cli()
