"""``HaDiscoveryPublisher``: Home Assistant discovery and HA commands on the bridge's broker connection.

HA commands take exactly the path of a ``<base>/command/<name>`` message: :meth:`HaDiscoveryPublisher.handle`
translates an alarm-panel or bypass-switch payload into a command message and hands it to the
:class:`~pydmp.mqtt.dispatch.CommandDispatcher` (retained messages dropped, bounded queue, one worker, the
availability and hazardous gates, a result on ``<base>/command/<name>/result`` with ``id`` ``ha:<...>``). No
payload byte is logged.
"""

import logging
from typing import Final, final

from .client import BrokerClient, InboundMessage
from .dispatch import CommandDispatcher
from .ha_config import AlarmPanelConfig, HaDiscoveryConfig
from .ha_discovery import HaCommand, alarm_command, bypass_command
from .state import StatePublisher
from .topics import Topics, encode_json

_LOG = logging.getLogger(__name__)
_SHOWN: Final = 96
"""Characters of a topic shown in a log record (a topic level can be any text)."""


@final
class HaDiscoveryPublisher:
    """Publish the HA discovery payload and route HA's commands into the command dispatcher."""

    def __init__(
        self,
        *,
        publisher: StatePublisher,
        topics: Topics,
        cfg: HaDiscoveryConfig,
        qos: int,
        dispatcher: CommandDispatcher | None,
    ) -> None:
        """Create the publisher.

        Args:
            publisher: The bridge's publisher (every publish goes through it).
            topics: The bridge's topics.
            cfg: The ``mqtt.ha_discovery`` settings.
            qos: QoS of every subscription and of the discovery payload.
            dispatcher: The command dispatcher; ``None`` while ``mqtt.commands.enabled`` is false, and then no
                command topic is subscribed or advertised.
        """
        self._publisher, self._topics, self._cfg, self._qos = (
            publisher,
            topics,
            cfg,
            qos,
        )
        self._dispatcher = dispatcher
        self._panels: dict[str, AlarmPanelConfig] = {topics.ha_alarm_command(p.id): p for p in cfg.alarm_panels}

    async def start(self, client: BrokerClient) -> None:
        """Subscribe on a new broker connection: with commands, the HA command topics.

        Args:
            client: The connected broker client.

        Raises:
            BrokerConnectionError: If a subscription fails (the bridge reconnects).
        """
        if self._dispatcher is None:
            return
        for topic in self._panels:
            await client.subscribe(topic, qos=self._qos)
        await client.subscribe(self._topics.ha_zone_bypass_filter(), qos=self._qos)

    def handle(self, message: InboundMessage) -> bool:
        """Take a message on one of this publisher's topics (never blocks).

        Args:
            message: A message the broker delivered.

        Returns:
            Whether the topic was this publisher's (then nothing else may handle it).
        """
        if self._dispatcher is None or not message.topic.startswith(f"{self._topics.base}/ha/"):
            return False
        command = self._command(message)
        if command is None:
            _LOG.warning(
                "HA command on %r ignored: %d bytes match no configured action",
                message.topic[:_SHOWN],
                len(message.payload),
            )
            return True
        (name, fields), request_id = command
        payload = encode_json({**fields, "id": f"ha:{request_id}"})
        self._dispatcher.submit(
            InboundMessage(
                topic=self._topics.command_topic(name),
                payload=payload,
                retain=message.retain,
            )
        )
        return True

    def _command(self, message: InboundMessage) -> tuple[HaCommand, str] | None:
        """The command a message on a ``<base>/ha/...`` topic asks for, and its request id."""
        panel = self._panels.get(message.topic)
        if panel is not None:
            command, request_id = alarm_command(panel, message.payload), panel.id
        elif (zone := self._topics.ha_bypass_zone(message.topic)) is not None:
            command, request_id = (
                bypass_command(zone, message.payload),
                f"zone_{zone}_bypass",
            )
        else:
            return None
        return None if command is None else (command, request_id)
