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
from .. import exceptions as exc_
from .._config import ConfigError, PanelSettings, config_not_found, exit_code_for
from ._render import Reporter

_LOG = logging.getLogger(__name__)

type CommandBody = Callable[Concatenate[DMPPanel, Reporter, ...], Awaitable[None]]


def failure_text(error: BaseException) -> str:
    """Return the text a command failure is reported with: a hazardous refusal names the opt-in flag.

    Args:
        error: The command failure.

    Returns:
        ``str(error)``, or for ``DMPHazardousDisabledError`` how to opt in.
    """
    if isinstance(error, exc_.DMPHazardousDisabledError):
        return f"refused: {error.command} is hazardous; re-run with --allow-hazardous"
    return str(error)


@dataclass(frozen=True, slots=True)
class CliState:
    """Group-level state on ``ctx.obj``: the config path, its settings or why they could not be read, the flags.

    ``settings`` is ``None`` when the file is absent or invalid; ``settings_error`` holds the invalid file's error,
    which only a panel verb reports (``listen`` and ``discover`` read no config).
    """

    config_path: Path
    settings: PanelSettings | None
    settings_error: ConfigError | None = None
    allow_hazardous: bool = False
    show_secrets: bool = False


type SecretPrompt = Callable[[Mapping[str, object]], Mapping[str, object]]


def panel_command(
    name: str, *, progress: str | None = None, secrets: SecretPrompt | None = None
) -> Callable[[CommandBody], click.Command]:
    """Turn ``async def body(panel, out, *, <params>)`` into the click command ``name`` with ``--json/-j``.

    Write the ``@click.argument``/``@click.option`` decorators below ``@panel_command(...)``: they collect on
    the body, and the command takes them in declaration order, as click's own ``command()`` does. The body's
    docstring is the command's help. A ``click.ClickException`` or ``click.Abort`` from the body passes
    through unchanged (a ``click.BadParameter`` exits 2); every other exception is a command failure.

    Args:
        name: The command name.
        progress: A progress line shown (text mode only) before connecting to the panel.
        secrets: For a hazardous verb: reads codes or PINs at hidden prompts, given the verb's parameters, and
            returns extra keywords for the body. It runs before connecting (no prompt can outlast the panel's
            idle timeout) and only under ``--allow-hazardous`` (a refused verb prompts for nothing).

    Returns:
        A decorator building the command from the body.
    """

    def decorate(body: CommandBody) -> click.Command:
        @functools.wraps(body)
        def callback(*, as_json: bool, **params: object) -> None:
            state = click.get_current_context().find_object(CliState)
            if state is None:
                raise click.UsageError("pydmp commands must run under the pydmp group")
            if state.settings_error is not None:
                raise click.ClickException(str(state.settings_error))
            if secrets is not None and state.allow_hazardous:
                params = {**params, **secrets(params)}
            out = Reporter(as_json=as_json, show_secrets=state.show_secrets)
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
    panel = DMPPanel(port=settings.port, timeout=settings.timeout, allow_hazardous=state.allow_hazardous)
    try:
        if progress is not None:
            out.progress(progress)
        await panel.connect(settings.host, settings.account, settings.remote_key)
        await body(panel, out, **params)
    except (click.ClickException, click.Abort):
        raise  # click's own usage errors and aborts keep click's text and exit status
    except Exception as exc:  # noqa: BLE001 -- the one CLI failure boundary; exit status via exit_code_for
        _LOG.debug("CLI command %s failed", name, exc_info=True)
        out.fail(exc, exit_code=exit_code_for(exc), text=failure_text(exc))
    finally:
        await panel.disconnect()
