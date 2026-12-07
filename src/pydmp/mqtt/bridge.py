"""``MqttBridge``: one supervised panel session published to an existing MQTT broker.

The supervisor's ``resync`` hook and availability callback only queue; one panel task publishes from that queue
and polls ``refresh()`` every ``poll.refresh`` s while available. Every publish goes through the ``StatePublisher``,
so a broker error never reaches the panel side. Wire requests come only from ``refresh()`` and, with
``mqtt.commands.enabled``, from the :class:`~pydmp.mqtt.dispatch.CommandDispatcher`'s single worker through public
``DMPPanel`` methods. Those share the session's wire lock, one request at a time, and may run between ``?WB``
pages (docs/protocol.md "Session": ``?WA``/``?WB``/``?WX`` share one cursor; it is silent on control commands).
"""

import asyncio
import functools
import logging
from collections.abc import Awaitable, Coroutine
from typing import Final, final

from .. import (
    Availability,
    Backoff,
    Clock,
    DMPError,
    DMPInvalidParameterError,
    DMPPanel,
    DMPStatusServer,
    MonotonicClock,
    PanelCredentials,
    PanelSnapshot,
    PanelSupervisor,
)
from ..const.events import DMPEventType
from .client import AiomqttClient, BrokerClient, BrokerFactory
from .config import MqttConfig
from .connection import broker_settings, stay_connected
from .dispatch import CommandDispatcher
from .ha_discovery import node_id
from .ha_publisher import HaDiscoveryPublisher
from .inbox import EventInbox, RefreshOverlay
from .payloads import OFFLINE, ONLINE, encode_area, encode_event, encode_zone, snapshot_payloads
from .state import StatePublisher
from .topics import Topics

_LOG = logging.getLogger(__name__)

PANEL_CALL_WAIT_SECONDS: Final = 3 * 10.0
"""How long the shutdown waits for panel calls in flight (a poll, a resync, a command) before cancelling them.

The bound the supervisor gives a reconnect attempt in ``stop()``: a call still running then (a ``resync`` that
never returns) is cancelled, which closes its session if a request is on the wire (no ``!V0`` then).
"""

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
        self._config, self._clock = config, clock or MonotonicClock()
        self._factory = broker_factory
        self._topics = Topics(config.base_topic, config.ha_discovery.prefix)
        self._publisher = StatePublisher(self._topics, qos=config.qos, retain=config.retain)
        settings = broker_settings(config, self._topics)
        self._broker = functools.partial(stay_connected, broker_factory, settings, self._serve, self._clock)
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
        self._inbox, self._overlay = EventInbox(panel.account), RefreshOverlay()
        self._stopping, self._finished = asyncio.Event(), asyncio.Event()
        self._running = False
        self._panel_calls: set[Awaitable[object]] = set()

    async def run(self) -> None:
        """Run until :meth:`stop`, or until the panel refuses the key or account.

        Raises:
            ConfigError: If the Serial 3 listener cannot bind ``mqtt.listener`` (not a local address, or the port
                is in use); nothing else has started then.
            DMPAuthenticationError: If the panel refuses the login for good (wrong key or account); the bridge
                publishes ``offline`` and stops instead of retrying, so the key is never locked out.
            DMPInvalidParameterError: If no login can carry the key or account (refused before any I/O), likewise.
            RuntimeError: If this bridge has already run or is running (a bridge runs once).
        """
        if self._running or self._finished.is_set():
            raise RuntimeError("MqttBridge.run() can be called once")
        self._running = True
        unsubscribe = self._supervisor.on_availability_change(lambda *change: self._changes.put_nowait(change))
        stopping = asyncio.create_task(self._stopping.wait())
        tasks: list[asyncio.Task[None]] = []
        try:
            if self._listener is not None and self._config.listener is not None:  # first: a bind failure starts nothing
                await self._inbox.listen(self._listener, self._config.listener)
            tasks.append(asyncio.create_task(self._broker(), name="pydmp-mqtt-broker"))
            tasks.append(asyncio.create_task(self._panel_loop(), name="pydmp-mqtt-panel"))
            if self._listener is not None:
                tasks.append(asyncio.create_task(self._event_loop(), name="pydmp-mqtt-events"))
            if self._dispatcher is not None:
                tasks.append(asyncio.create_task(self._dispatcher.run(), name="pydmp-mqtt-commands"))
            await asyncio.wait({stopping, *tasks}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopping.cancel()
            try:
                await _to_the_end(self._shutdown(tasks))  # a second cancel must not skip the logout
            finally:
                for task in tasks:
                    task.cancel()  # a no-op unless the shutdown failed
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
        async with self._factory(broker_settings(self._config, self._topics)) as client:
            await client.publish(topic, b"", qos=self._config.qos, retain=True)
        _LOG.info("HA discovery device purged: %s", topic)

    async def _shutdown(self, tasks: list[asyncio.Task[None]]) -> None:
        broker, others = tasks[:1], tasks[1:]
        if self._listener is not None:
            await self._listener.stop()
        await _cancel(others)
        await self._publisher.update(self._topics.availability, OFFLINE, force=True)
        await self._end_panel_calls()  # interrupted panel calls and commands end first, so the logout still goes out
        if self._ha is not None:
            await self._ha.aclose()
        await self._panel.stop_keepalive()  # a !H on the wire ends too: disconnect() would cancel it, losing !V0
        await self._supervisor.stop()  # its reconnect in flight gets the same bound, then it logs out
        await _cancel(broker)

    async def _end_panel_calls(self) -> None:
        """Wait up to ``PANEL_CALL_WAIT_SECONDS`` for the panel calls in flight, then cancel what still runs."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + PANEL_CALL_WAIT_SECONDS
        while (calls := self._in_flight()) and (remaining := deadline - loop.time()) > 0:
            await asyncio.wait(calls, timeout=remaining)  # a resync may add one meanwhile
        if hung := self._in_flight():
            _LOG.warning("Panel call still running after %.1f s; cancelling it", PANEL_CALL_WAIT_SECONDS)
            for call in hung:
                call.cancel()
            await asyncio.wait(hung, timeout=PANEL_CALL_WAIT_SECONDS)

    def _in_flight(self) -> set[asyncio.Future[object]]:
        calls: list[Awaitable[object]] = [*self._panel_calls]
        if self._dispatcher is not None and (command := self._dispatcher.in_flight) is not None:
            calls.append(command)  # an MQTT command gets the same bound
        return {future for call in calls if not (future := asyncio.ensure_future(call)).done()}  # each a future

    async def _shielded[T](self, call: Coroutine[object, object, T]) -> T:
        """Await a panel call no cancel interrupts (that would close the session and lose the logout)."""
        future = asyncio.ensure_future(call)
        self._panel_calls.add(future)
        future.add_done_callback(self._panel_calls.discard)
        return await asyncio.shield(future)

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

    async def _refreshed(self) -> PanelSnapshot:
        """``refresh()``; events applied meanwhile are applied again over its scan in the step that stored it."""
        with self._overlay.during() as applied:
            snapshot = await self._panel.refresh()
        for event in applied:
            self._panel.apply_event(event)
        return snapshot

    async def _resync(self) -> None:
        self._changes.put_nowait(await self._shielded(self._refreshed()))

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
        """Connect the supervisor, retrying with backoff; ``False`` when the key or account can never log in."""
        delays = Backoff().delays()
        while True:
            try:
                await self._shielded(self._supervisor.start())
            except DMPError as exc:
                refused = self._supervisor.availability is Availability.AUTH_FAILED
                if refused or isinstance(exc, DMPInvalidParameterError):  # a key no login can carry: never sent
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
        try:
            snapshot = await self._shielded(self._refreshed())
        except DMPError as exc:
            _LOG.warning("Panel refresh failed (%s); the supervisor reconnects a lost session", type(exc).__name__)
            return
        await self._publish_snapshot(snapshot, force=force)

    async def _publish_snapshot(self, snapshot: PanelSnapshot, *, force: bool) -> None:
        identity = self._panel.identity
        # Areas and zones from the live handles, read as each is published: never older than an event since.
        areas = (self._panel.area(area.number) for area in snapshot.areas)
        zones = (self._panel.zone(zone.number) for zone in snapshot.zones)
        for topic, payload in snapshot_payloads(self._topics, identity, snapshot, areas=areas, zones=zones):
            await self._publisher.update(topic, payload, force=force)
        self._refreshed_areas = frozenset(area.number for area in snapshot.areas)
        if self._ha is not None:
            await self._ha.publish_discovery(identity, snapshot)
            # The areas the refresh names (a handle it no longer names keeps its last state), read from the live
            # handles like the area topics above, so an event applied over the scan counts too.
            await self._ha.publish_alarm_states({a.number: self._panel.area(a.number) for a in snapshot.areas})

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
            event = await self._inbox.get()
            await self._publisher.publish_event(encode_event(event))
            if event.category is DMPEventType.ZONE_ALARM and not event.is_replay:
                self._request_poll()  # it changes no state itself: the alarm flag comes from ?WA
            if not self._panel.apply_event(event):
                continue
            self._overlay.record(event)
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
    await asyncio.gather(*tasks, return_exceptions=True)  # waits only; run() reads each task's outcome


async def _to_the_end(call: Coroutine[object, object, None]) -> None:
    """Await ``call`` to its end even when cancelled meanwhile; then raise that cancel."""
    task, cancelled = asyncio.ensure_future(call), False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if cancelled:
        raise asyncio.CancelledError
