"""``HaDiscoveryPublisher``: Home Assistant discovery and HA commands on the bridge's broker connection.

Every publish goes through the bridge's :class:`~pydmp.mqtt.state.StatePublisher` (cached, so a broker reconnect
republishes the device payload too, and a broker error never reaches the panel side). The publisher remembers
the platform of each component of the last payload that reached the broker: a component missing from a later
payload is sent as ``{"p": <platform>}`` (HA's removal) until a payload carrying that removal reaches the broker,
then omitted. HA's birth message (``online`` on ``<prefix>/status``) schedules one forced
republish after a random delay; another ``online`` meanwhile reschedules it.

HA commands take exactly the path of a ``<base>/command/<name>`` message: :meth:`HaDiscoveryPublisher.handle`
translates an alarm-panel or bypass-switch payload into a command message and hands it to the
:class:`~pydmp.mqtt.dispatch.CommandDispatcher` (retained messages dropped, bounded queue, one worker, the
availability and hazardous gates, a result on ``<base>/command/<name>/result`` with ``id`` ``ha:<...>``). No
payload byte is logged.
"""

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Awaitable, Callable, Mapping
from typing import Final, final

from .. import PanelIdentity, PanelSnapshot
from .client import BrokerClient, InboundMessage
from .dispatch import CommandDispatcher
from .ha_config import AlarmPanelConfig, HaDiscoveryConfig
from .ha_discovery import (
    HaCommand,
    JsonObject,
    alarm_command,
    alarm_panel_state,
    bypass_command,
    device_components,
    device_payload,
    node_id,
)
from .payloads import ONLINE, AreaView, encode_json
from .state import StatePublisher
from .topics import Topics

_LOG = logging.getLogger(__name__)
_SHOWN: Final = 96
"""Characters of a topic shown in a log record (a topic level can be any text)."""


def _uniform(high: float) -> float:
    """A random delay of 0 to ``high`` seconds (``secrets``: spreads the bridges HA's birth wakes at once)."""
    return secrets.SystemRandom().uniform(0, high)


@final
class HaDiscoveryPublisher:
    """Publish the HA discovery payload and route HA's commands into the command dispatcher."""

    def __init__(  # noqa: PLR0913 - keyword-only collaborators and two injectable timing hooks
        self,
        *,
        publisher: StatePublisher,
        topics: Topics,
        cfg: HaDiscoveryConfig,
        qos: int,
        dispatcher: CommandDispatcher | None,
        jitter: Callable[[float], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Create the publisher.

        Args:
            publisher: The bridge's publisher (every publish goes through it).
            topics: The bridge's topics.
            cfg: The ``mqtt.ha_discovery`` settings.
            qos: QoS of every subscription.
            dispatcher: The command dispatcher; ``None`` while ``mqtt.commands.enabled`` is false, and then no
                command topic is subscribed or advertised.
            jitter: Picks the birth republish delay from its maximum; default uniform at random.
            sleep: Waits that long.
        """
        self._publisher, self._topics, self._cfg, self._qos = publisher, topics, cfg, qos
        self._dispatcher = dispatcher
        self._jitter, self._sleep = jitter or _uniform, sleep
        self._panels: dict[str, AlarmPanelConfig] = {topics.ha_alarm_command(p.id): p for p in cfg.alarm_panels}
        self._platforms: dict[str, str] = {}
        self._latest: tuple[PanelIdentity, PanelSnapshot] | None = None
        self._pending: asyncio.Task[None] | None = None
        self._closed = False

    async def start(self, client: BrokerClient) -> None:
        """Subscribe on a new broker connection: HA's birth topic, and with commands the HA command topics.

        Args:
            client: The connected broker client.

        Raises:
            BrokerConnectionError: If a subscription fails (the bridge reconnects).
        """
        await client.subscribe(self._topics.ha_birth, qos=self._qos)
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
        if message.topic == self._topics.ha_birth:
            if message.payload == ONLINE:
                self._schedule_republish()
            return True
        if self._dispatcher is None or not self._topics.is_ha_command(message.topic):
            return False
        command = self._command(message)
        if command is None:
            shown = message.topic[:_SHOWN]
            _LOG.warning("HA command on %r ignored: %d bytes match no configured action", shown, len(message.payload))
            return True
        (name, fields), request_id = command
        payload = encode_json({**fields, "id": f"ha:{request_id}"})
        topic = self._topics.command_topic(name)
        self._dispatcher.submit(InboundMessage(topic=topic, payload=payload, retain=message.retain))
        return True

    async def publish_discovery(self, identity: PanelIdentity, snapshot: PanelSnapshot, *, force: bool = False) -> None:
        """Publish the device payload of this refresh (when it changed, or ``force``).

        Args:
            identity: The panel's identity.
            snapshot: The latest refresh (kept for the next birth republish).
            force: Publish even when the payload is unchanged.
        """
        self._latest = (identity, snapshot)
        commands = self._dispatcher is not None
        components = device_components(identity, snapshot, self._cfg, self._topics, commands_enabled=commands)
        removed: dict[str, JsonObject] = {
            cid: {"p": platform} for cid, platform in self._platforms.items() if cid not in components
        }
        payload = device_payload(identity, self._cfg, self._topics, qos=self._qos, components=components | removed)
        topic = self._topics.ha_device_config(node_id(identity))
        if await self._publisher.update(topic, encode_json(payload), force=force):
            _LOG.info("HA discovery published: %d components, %d removed", len(components), len(removed))
        if self._publisher.delivered(topic):  # HA has the removals now; until then every payload repeats them
            self._platforms = {cid: str(component["p"]) for cid, component in components.items()}

    async def publish_alarm_states(self, areas: Mapping[int, AreaView]) -> None:
        """Publish each configured alarm panel's state (when it changed; nothing while it is unknown).

        Args:
            areas: The latest areas by number.
        """
        for panel in self._cfg.alarm_panels:
            state = alarm_panel_state(panel, areas)
            if state is not None:
                await self._publisher.update(self._topics.ha_alarm_state(panel.id), state.encode())

    async def aclose(self) -> None:
        """Cancel a pending birth republish and wait for it to end; later birth messages schedule nothing."""
        self._closed = True
        pending, self._pending = self._pending, None
        if pending is not None:
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pending

    def _schedule_republish(self) -> None:
        if self._closed:  # shutting down: a task created now would outlive the bridge
            return
        if self._pending is not None:
            self._pending.cancel()  # a second "online" while one is pending: start the delay over
        self._pending = asyncio.get_running_loop().create_task(self._republish())

    async def _republish(self) -> None:
        delay = self._jitter(self._cfg.jitter)
        _LOG.debug("HA birth: discovery republish in %.1f s", delay)
        await self._sleep(delay)
        if self._latest is not None:
            await self.publish_discovery(*self._latest, force=True)
        if not self._publisher.retain:  # nothing retained for HA to read: every state and availability again
            await self._publisher.republish_all()

    def _command(self, message: InboundMessage) -> tuple[HaCommand, str] | None:
        """The command a message on a ``<base>/ha/...`` topic asks for, and its request id."""
        panel = self._panels.get(message.topic)
        if panel is not None:
            command, request_id = alarm_command(panel, message.payload), panel.id
        elif (zone := self._topics.ha_bypass_zone(message.topic)) is not None:
            command, request_id = bypass_command(zone, message.payload), f"zone_{zone}_bypass"
        else:
            return None
        return None if command is None else (command, request_id)
