"""The `panel_command` runner: settings, connect, error reporting and guaranteed disconnect for every verb."""

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Concatenate

import click

from .. import DMPPanel
from ._config import PanelSettings, config_not_found
from ._render import Reporter

_LOG = logging.getLogger(__name__)

type CommandBody = Callable[Concatenate[DMPPanel, Reporter, ...], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class CliState:
    """Group-level state on ``ctx.obj``: the config path and its settings (``None`` when the file is absent)."""

    config_path: Path
    settings: PanelSettings | None


def panel_command(name: str, *, progress: str | None = None) -> Callable[[CommandBody], click.Command]:
    """Turn ``async def body(panel, out, *, <params>)`` into the click command ``name`` with ``--json/-j``.

    Write the ``@click.argument``/``@click.option`` decorators below ``@panel_command(...)``: they collect on
    the body, and the command takes them in declaration order, as click's own ``command()`` does. The body's
    docstring is the command's help. A ``click.ClickException`` or ``click.Abort`` from the body passes
    through unchanged (a ``click.BadParameter`` exits 2); every other exception is a command failure.

    Args:
        name: The command name.
        progress: A progress line shown (text mode only) before connecting to the panel.

    Returns:
        A decorator building the command from the body.
    """

    def decorate(body: CommandBody) -> click.Command:
        @functools.wraps(body)
        def callback(*, as_json: bool, **params: object) -> None:
            state = click.get_current_context().find_object(CliState)
            if state is None:
                raise click.UsageError("pydmp commands must run under the pydmp group")
            out = Reporter(as_json=as_json)
            asyncio.run(_execute(name, body, state=state, out=out, params=params, progress=progress))

        json_option = click.Option(["--json", "-j", "as_json"], is_flag=True, help="Output JSON instead of text")
        click_params = [*reversed(getattr(body, "__click_params__", ())), json_option]
        return click.Command(name, callback=callback, params=click_params, help=body.__doc__)

    return decorate


async def _execute(
    name: str,
    body: CommandBody,
    *,
    state: CliState,
    out: Reporter,
    params: Mapping[str, object],
    progress: str | None,
) -> None:
    """Connect with the configured settings, run ``body``, report any failure and always disconnect."""
    _LOG.info("CLI: %s", name)
    settings = state.settings
    if settings is None:
        out.fail(FileNotFoundError(config_not_found(state.config_path)))
    panel = DMPPanel(port=settings.port, timeout=settings.timeout)
    try:
        if progress is not None:
            out.progress(progress)
        await panel.connect(settings.host, settings.account, settings.remote_key)
        await body(panel, out, **params)
    except (click.ClickException, click.Abort):
        raise  # click's own usage errors and aborts keep click's text and exit status
    except Exception as exc:  # noqa: BLE001 -- the one CLI failure boundary; exit status 1 via Reporter.fail
        _LOG.debug("CLI command %s failed", name, exc_info=True)
        out.fail(exc)
    finally:
        await panel.disconnect()
