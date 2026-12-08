"""The bridge's broker side: its connection settings (with the last will) and the reconnect loop.

Every broker error ends here: :class:`~pydmp.mqtt.state.StatePublisher` turns a failed publish into a lost
connection, and :func:`stay_connected` backs off and reconnects, so a broker outage never reaches the panel side.
"""

import logging
from collections.abc import Awaitable, Callable

from .. import Backoff, Clock
from .client import BrokerClient, BrokerConnectionError, BrokerFactory, BrokerSettings, Will
from .config import MqttConfig
from .payloads import OFFLINE
from .topics import Topics

_LOG = logging.getLogger(__name__)


def broker_settings(config: MqttConfig, topics: Topics) -> BrokerSettings:
    """Build the broker connection's settings; the last will publishes ``offline`` on ``<base>/availability``.

    The will is retained exactly when ``mqtt.retain`` retains availability: a retained will that a later,
    unretained ``online`` cannot replace would show the bridge offline to every new subscriber.

    Args:
        config: The bridge configuration.
        topics: The bridge's topics.

    Returns:
        The settings of every connection attempt.
    """
    broker = config.broker
    return BrokerSettings(
        host=broker.host,
        port=broker.port,
        client_id=config.client_id,
        username=broker.username,
        password=broker.password,
        tls=None if config.tls is None else config.tls.context,
        will=Will(topics.availability, OFFLINE, config.qos, retain=config.retain),
    )


async def stay_connected(
    factory: BrokerFactory,
    settings: BrokerSettings,
    serve: Callable[[BrokerClient], Awaitable[None]],
    clock: Clock,
) -> None:
    """Stay connected to the broker until cancelled: ``serve`` uses each connection until it is lost.

    Between attempts it waits ``Backoff().delays()`` on ``clock``; a successful connect starts the backoff over.

    Args:
        factory: Builds a broker connection from ``settings``.
        settings: Where and how to connect.
        serve: Uses one connection until it is lost (the bridge's publisher republishes first).
        clock: Time source of the backoff.
    """
    delays = Backoff().delays()
    while True:
        try:
            async with factory(settings) as client:
                delays = Backoff().delays()
                _LOG.info(
                    "MQTT broker %s:%d connected as %s",
                    settings.host,
                    settings.port,
                    settings.client_id,
                )
                await serve(client)
            reason = "connection lost"
        except BrokerConnectionError as exc:
            reason = str(exc)
        delay = next(delays)
        message = "MQTT broker %s:%d unavailable (%s); reconnecting in %.0f s"
        _LOG.warning(message, settings.host, settings.port, reason, delay)
        await clock.sleep(delay)
