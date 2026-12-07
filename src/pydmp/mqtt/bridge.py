"""``MqttBridge``: one supervised panel session published to an existing MQTT broker.

The panel side is a :class:`pydmp.PanelSupervisor`: its ``resync`` hook only refreshes and queues the snapshot,
its availability callback only queues the change. One panel task publishes from that queue and polls
``refresh()`` every ``poll.refresh`` seconds while the panel is available. The broker side is one broker task.
Every publish goes through the :class:`~pydmp.mqtt.state.StatePublisher`, so a broker error never reaches the
panel side, and the bridge sends no wire request of its own: only ``refresh()`` (docs/protocol.md "Session":
``?WA``/``?WB``/``?WX`` share one cursor).
"""

import asyncio
import logging
from typing import Final, final

from .. import (
    Availability,
    Backoff,
    Clock,
    DMPError,
    DMPPanel,
    DMPStatusServer,
    MonotonicClock,
    PanelCredentials,
    PanelSnapshot,
    PanelSupervisor,
    ParsedEvent,
    account_matches,
)
from ..const.events import DMPEventType
from .client import AiomqttClient, BrokerClient, BrokerConnectionError, BrokerFactory, BrokerSettings, Will
from .config import MqttConfig
from .dispatch import CommandDispatcher
from .ha_discovery import node_id
from .ha_publisher import HaDiscoveryPublisher
from .state import StatePublisher
from .topics import OFFLINE, ONLINE, Topics, encode_area, encode_event, encode_zone, snapshot_payloads

_LOG = logging.getLogger(__name__)

EVENT_QUEUE: Final = 256
"""Serial 3 events held for publishing; when full the oldest is dropped (like the listener's own queue)."""

type _Change = tuple[Availability, DMPError | None] | PanelSnapshot | None
"""An availability change and its error, a resync snapshot, or ``None``: time to poll."""


@final
class MqttBridge:
    """Publish one panel's state and events to an MQTT broker until stopped."""

    _refreshed_areas: frozenset[int] = frozenset()  # the areas of the last published refresh
    _poll_queued = False  # a refresh asked for by an event or a command is queued and has not started
    _terminal: DMPError | None = None

    def __init__(
        self, config: MqttConfig, *, broker_factory: BrokerFactory = AiomqttClient, clock: Clock | None = None
    ) -> None:
        """Create a stopped bridge.

        Args:
            config: The bridge configuration.
            broker_factory: Builds a broker connection from its settings (the aiomqtt adapter by default).
            clock: Time source of every wait (poll interval, reconnect backoff); default ``MonotonicClock``.
        """
        self._config = config
        self._factory = broker_factory
        self._clock: Clock = clock or MonotonicClock()
        self._topics = Topics(config.base_topic, config.ha_discovery.prefix)
        self._publisher = StatePublisher(self._topics, qos=config.qos, retain=config.retain)
        panel, commands = config.panel, config.commands
        # Defence in depth: with no hazardous command named, the panel's own @hazardous gate refuses too.
        allow_hazardous = commands.enabled and bool(commands.hazardous)
        self._panel = DMPPanel(port=panel.port, timeout=panel.timeout, allow_hazardous=allow_hazardous)
        credentials = PanelCredentials(host=panel.host, account=panel.account, remote_key=panel.remote_key)
        self._supervisor = PanelSupervisor(self._panel, credentials, resync=self._resync, clock=self._clock)
        self._dispatcher: CommandDispatcher | None = None
        if commands.enabled:
            self._dispatcher = CommandDispatcher(
                panel=self._panel,
                publisher=self._publisher,
                topics=self._topics,
                config=commands,
                is_available=lambda: self._supervisor.availability is Availability.AVAILABLE,
                on_success=self._request_poll,
            )
        self._ha: HaDiscoveryPublisher | None = None
        if config.ha_discovery.enabled:
            self._ha = HaDiscoveryPublisher(
                publisher=self._publisher,
                topics=self._topics,
                cfg=config.ha_discovery,
                qos=config.qos,
                dispatcher=self._dispatcher,
                sleep=self._clock.sleep,
            )
        listener = config.listener
        self._listener = None if listener is None else DMPStatusServer(listener.host, listener.port)
        self._changes: asyncio.Queue[_Change] = asyncio.Queue()
        self._events: asyncio.Queue[ParsedEvent] = asyncio.Queue(EVENT_QUEUE)
        self._foreign_events = self._dropped_events = 0
        self._stopping = asyncio.Event()
        self._finished = asyncio.Event()
        self._running = False
        self._refreshing: asyncio.Task[PanelSnapshot] | None = None

    async def run(self) -> None:
        """Run until :meth:`stop`, or until the panel refuses the key or account.

        Raises:
            DMPAuthenticationError: If the panel refuses the login for good (wrong key or account); the bridge
                publishes ``offline`` and stops instead of retrying, so the key is never locked out.
        """
        self._running = True
        unsubscribe = self._supervisor.on_availability_change(self._on_availability)
        tasks = [
            asyncio.create_task(self._broker_loop(), name="pydmp-mqtt-broker"),
            asyncio.create_task(self._panel_loop(), name="pydmp-mqtt-panel"),
        ]
        if self._dispatcher is not None:
            tasks.append(asyncio.create_task(self._dispatcher.run(), name="pydmp-mqtt-commands"))
        stopping = asyncio.create_task(self._stopping.wait())
        try:
            if self._listener is not None:
                tasks.append(asyncio.create_task(self._event_loop(), name="pydmp-mqtt-events"))
                self._listener.subscribe(self._on_event)
                await self._listener.start()
            await asyncio.wait({stopping, *tasks}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopping.cancel()
            await self._shutdown(tasks)
            unsubscribe()
            self._running = False
            self._finished.set()
        for task in tasks:
            if not task.cancelled() and (error := task.exception()) is not None:
                raise error
        if self._terminal is not None:
            raise self._terminal

    async def stop(self) -> None:
        """Stop: publish ``offline``, log out of the panel, disconnect from the broker (idempotent)."""
        self._stopping.set()
        if self._running:
            await self._finished.wait()

    async def purge_ha_discovery(self) -> None:
        """Delete this panel's Home Assistant device: publish an empty retained payload to its discovery topic.

        Run it instead of :meth:`run` (``pydmp-mqtt --purge-ha-discovery``), with the bridge stopped: it logs in
        to the panel once for the ``?ZX1`` identity that names the device, then connects to the broker.

        Raises:
            DMPError: If the panel cannot be reached or refuses the login.
            BrokerConnectionError: If the broker cannot be reached or the publish fails.
        """
        panel = self._config.panel
        await self._panel.connect(panel.host, panel.account, panel.remote_key)
        try:
            topic = self._topics.ha_device_config(node_id(self._panel.identity))
        finally:
            await self._panel.disconnect()
        async with self._factory(self._broker_settings()) as client:
            await client.publish(topic, b"", qos=self._config.qos, retain=True)
        _LOG.info("HA discovery device purged: %s", topic)

    async def _shutdown(self, tasks: list[asyncio.Task[None]]) -> None:
        broker, *others = tasks
        if self._listener is not None:
            await self._listener.stop()
        await _cancel(others)
        if self._refreshing is not None:  # an interrupted poll ends first, so the logout below still goes out
            await asyncio.gather(self._refreshing, return_exceptions=True)
        if self._dispatcher is not None:  # ...and so does an interrupted command
            await self._dispatcher.settle()
        if self._ha is not None:
            await self._ha.aclose()
        await self._publisher.update(self._topics.availability, OFFLINE, force=True)
        await self._supervisor.stop()
        await _cancel([broker])

    def _broker_settings(self) -> BrokerSettings:
        config, broker = self._config, self._config.broker
        return BrokerSettings(
            host=broker.host,
            port=broker.port,
            client_id=config.client_id,
            username=broker.username,
            password=broker.password,
            tls=None if config.tls is None else config.tls.context,
            will=Will(self._topics.availability, OFFLINE, config.qos, retain=True),
        )

    async def _broker_loop(self) -> None:
        """Stay connected to the broker: republish everything after each connect, back off between attempts."""
        settings = self._broker_settings()
        delays = Backoff().delays()
        while True:
            try:
                async with self._factory(settings) as client:
                    delays = Backoff().delays()  # a successful connect starts the backoff over
                    _LOG.info("MQTT broker %s:%d connected as %s", settings.host, settings.port, settings.client_id)
                    await self._serve(client)
                reason = "connection lost"
            except BrokerConnectionError as exc:
                reason = str(exc)
            delay = next(delays)
            message = "MQTT broker %s:%d unavailable (%s); reconnecting in %.0f s"
            _LOG.warning(message, settings.host, settings.port, reason, delay)
            await self._clock.sleep(delay)

    async def _serve(self, client: BrokerClient) -> None:
        """Publish through ``client`` until it is lost; subscribe first and read the subscriptions meanwhile."""
        dispatcher, ha = self._dispatcher, self._ha
        if dispatcher is None and ha is None:
            await self._publisher.serve(client)
            return
        # A clean session: subscribe again on every connect.
        if dispatcher is not None:
            await client.subscribe(self._topics.command_filter(), qos=self._config.qos)
        if ha is not None:
            await ha.start(client)
        reader = asyncio.create_task(_read(client, dispatcher, ha))
        try:
            await self._publisher.serve(client)
        finally:
            await _cancel([reader])

    def _on_availability(self, availability: Availability, error: DMPError | None) -> None:
        self._changes.put_nowait((availability, error))

    def _on_event(self, event: ParsedEvent) -> None:
        if self._events.full():
            self._events.get_nowait()
            self._dropped_events += 1
            if self._dropped_events & (self._dropped_events - 1) == 0:  # 1, 2, 4, ...: a flood cannot flood the log
                _LOG.warning("MQTT event queue full (%d): %d oldest events dropped", EVENT_QUEUE, self._dropped_events)
        self._events.put_nowait(event)

    async def _resync(self) -> None:
        self._changes.put_nowait(await self._panel.refresh())

    async def _panel_loop(self) -> None:
        if not await self._start_panel():
            return
        await self._refresh(force=True)
        while self._terminal is None:
            change = await self._next_change()
            if isinstance(change, PanelSnapshot):
                await self._publish_snapshot(change, force=True)
            elif change is None:
                await self._refresh(force=False)
            else:
                await self._on_change(*change)

    async def _start_panel(self) -> bool:
        """Connect the supervisor, retrying with backoff; ``False`` when the panel refuses the key for good."""
        delays = Backoff().delays()
        while True:
            try:
                await self._supervisor.start()
            except DMPError as exc:
                if self._supervisor.availability is Availability.AUTH_FAILED:
                    self._terminal = exc
                    return False
                delay = next(delays)
                _LOG.warning("Panel unavailable (%s); retrying in %.0f s", type(exc).__name__, delay)
                await self._clock.sleep(delay)
            else:
                return True

    async def _next_change(self) -> _Change:
        """The next queued change; ``None`` after ``poll.refresh`` seconds without one while available."""
        if not self._changes.empty() or self._supervisor.availability is not Availability.AVAILABLE:
            return await self._changes.get()
        get = asyncio.ensure_future(self._changes.get())
        sleep = asyncio.ensure_future(self._clock.sleep(self._config.poll.refresh))
        try:
            await asyncio.wait({get, sleep}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            sleep.cancel()
            get.cancel()  # a no-op once it has a result
        return get.result() if get.done() else None

    async def _on_change(self, availability: Availability, error: DMPError | None) -> None:
        _LOG.info("Panel availability: %s", availability)
        if availability is Availability.AVAILABLE:
            await self._publisher.update(self._topics.availability, ONLINE)
        elif availability is not Availability.STOPPED:
            await self._publisher.update(self._topics.availability, OFFLINE)
        if availability is Availability.AUTH_FAILED:
            self._terminal = error

    def _request_poll(self) -> None:
        """With HA discovery on, queue one refresh at once; requests made before it starts merge into it.

        HA's alarm panels and switches show only published state, and the alarm flag comes only from ``?WA``.
        Merged, because Serial 3 frames are not authenticated: a flood of them starts one refresh, not one each.
        """
        if self._ha is not None and not self._poll_queued:
            self._poll_queued = True
            self._changes.put_nowait(None)

    async def _refresh(self, *, force: bool) -> None:
        self._poll_queued = False  # an event or command from here on needs another refresh
        # Shielded: a request whose caller is cancelled closes the session (fail-closed); stop() waits instead.
        self._refreshing = asyncio.ensure_future(self._panel.refresh())
        try:
            snapshot = await asyncio.shield(self._refreshing)
        except DMPError as exc:
            _LOG.warning("Panel refresh failed (%s); the supervisor reconnects a lost session", type(exc).__name__)
            return
        await self._publish_snapshot(snapshot, force=force)

    async def _publish_snapshot(self, snapshot: PanelSnapshot, *, force: bool) -> None:
        identity = self._panel.identity
        for topic, payload in snapshot_payloads(self._topics, identity, snapshot):
            await self._publisher.update(topic, payload, force=force)
        self._refreshed_areas = frozenset(area.number for area in snapshot.areas)
        if self._ha is not None:
            await self._ha.publish_discovery(identity, snapshot)
            # The refresh, not the registry: a handle the refresh no longer names keeps its last state.
            await self._ha.publish_alarm_states({area.number: area for area in snapshot.areas})

    async def _publish_area_event(self, number: int) -> None:
        area = self._panel.area(number)
        await self._publisher.update(self._topics.area(area.number), encode_area(area))
        if self._ha is None:
            return
        areas = {n: a for n, a in self._panel.areas.items() if n in self._refreshed_areas}
        if any(a.in_alarm for a in areas.values()):
            self._request_poll()  # an event carries no alarm flag: refresh it from ?WA
        await self._ha.publish_alarm_states(areas)

    async def _event_loop(self) -> None:
        """Publish each event of the panel's account, then apply it (replays are not) and publish what changed."""
        while True:
            event = await self._events.get()
            if not account_matches(event.account, self._config.panel.account):
                self._foreign_events += 1
                _LOG.debug("Serial 3 event of another account dropped (%d so far)", self._foreign_events)
                continue
            await self._publisher.publish_event(encode_event(event))
            if event.category is DMPEventType.ZONE_ALARM and not event.is_replay:
                self._request_poll()  # it changes no state itself: the alarm flag comes from ?WA
            if not self._panel.apply_event(event):
                continue
            if event.category is DMPEventType.ARMING_STATUS and event.area_number is not None:
                await self._publish_area_event(event.area_number)
            elif event.zone_number is not None:
                zone = self._panel.zone(event.zone_number)
                await self._publisher.update(self._topics.zone(zone.number), encode_zone(zone))


async def _read(client: BrokerClient, dispatcher: CommandDispatcher | None, ha: HaDiscoveryPublisher | None) -> None:
    async for message in client.messages():
        if ha is not None and ha.handle(message):
            continue
        if dispatcher is not None:
            dispatcher.submit(message)


async def _cancel(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.wait(tasks)
