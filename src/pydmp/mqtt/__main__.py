"""``pydmp-mqtt``: run the MQTT bridge from a config file until SIGTERM or SIGINT (``python -m pydmp.mqtt``).

``--purge-ha-discovery`` instead deletes the panel's Home Assistant device (an empty retained discovery
payload) and exits.
"""

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from collections.abc import Sequence
from pathlib import Path

from .. import DMPError
from .._config import ConfigError, exit_code_for
from .bridge import MqttBridge
from .client import BrokerConnectionError
from .config import MqttConfig, load_bridge_config

_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)


def main(argv: Sequence[str] | None = None) -> None:
    """Load the config, run the bridge, and stop it cleanly on SIGTERM or SIGINT.

    Args:
        argv: Command-line arguments without the program name; default ``sys.argv[1:]``.

    Raises:
        SystemExit: On a config error (status 1) or a terminal ``DMPError`` such as a refused remote key (its
            ``EXIT_CODES`` status), after ``Error: <message>`` on stderr and without a traceback; 130 on a
            Ctrl-C that reached the loop as ``KeyboardInterrupt`` (no signal handlers on Windows' event loops).
    """
    parser = argparse.ArgumentParser(prog="pydmp-mqtt", description="Publish a DMP panel to an MQTT broker.")
    parser.add_argument("--config", "-c", type=Path, default=Path("config.yaml"), help="configuration file path")
    parser.add_argument("--debug", "-d", action="store_true", help="enable debug logging")
    parser.add_argument(
        "--purge-ha-discovery",
        action="store_true",
        help="delete the panel's Home Assistant device (stop the bridge first), then exit",
    )
    args = parser.parse_args(argv)
    level = logging.DEBUG if args.debug else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        config = load_bridge_config(args.config)
        asyncio.run(MqttBridge(config).purge_ha_discovery() if args.purge_ha_discovery else _serve(config))
    except (ConfigError, DMPError, BrokerConnectionError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        raise SystemExit(exit_code_for(exc)) from None
    except KeyboardInterrupt:  # asyncio.run cancelled the bridge first, so it has already stopped cleanly
        raise SystemExit(130) from None


async def _serve(config: MqttConfig) -> None:
    bridge = MqttBridge(config)
    loop = asyncio.get_running_loop()
    stopping: list[asyncio.Task[None]] = []  # strong references to the stop() tasks
    for signum in _STOP_SIGNALS:  # removed again when asyncio.run closes the loop
        with contextlib.suppress(NotImplementedError):  # no signal handlers on Windows' event loops
            loop.add_signal_handler(signum, lambda: stopping.append(loop.create_task(bridge.stop())))
    await bridge.run()


if __name__ == "__main__":
    main()
