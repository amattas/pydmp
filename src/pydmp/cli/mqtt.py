"""MQTT bridge command of the PyDMP CLI (``pip install pydmp[mqtt]``)."""

from typing import Final

import click

from ._runner import CliState

_MQTT_DEPENDENCIES: Final = frozenset({"aiomqtt", "paho"})


@click.command("mqtt")
@click.pass_obj
def mqtt(state: CliState) -> None:
    """Publish the panel to an MQTT broker (the config file's mqtt: section) until Ctrl+C."""
    try:
        from ..mqtt.__main__ import main  # lazy: the [mqtt] extra is optional
    except ImportError as exc:
        if (exc.name or "").partition(".")[0] not in _MQTT_DEPENDENCIES:
            raise
        raise click.ClickException(str(exc)) from None
    main(["--config", str(state.config_path)])


COMMANDS: Final[tuple[click.Command, ...]] = (mqtt,)
