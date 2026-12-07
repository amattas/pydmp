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
from collections.abc import Awaitable, Coroutine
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
from .._config import ConfigError
from ..const.events import DMPEventType
from .client import AiomqttClient, BrokerFactory
from .config import MqttConfig
from .connection import broker_settings, stay_connected
from .payloads import OFFLINE, ONLINE, encode_area, encode_event, encode_zone, snapshot_payloads
from .state import StatePublisher
from .topics import Topics

_LOG = logging.getLogger(__name__)

EVENT_QUEUE: Final = 256
"""Serial 3 events held for publishing; when full the oldest is dropped (like the listener's own queue)."""

type _Change = tuple[Availability, DMPError | None] | PanelSnapshot | None
"""An availability change and its error, a resync snapshot, or ``None``: time to poll."""


@final
class MqttBridge:
    """Publish one panel's state and events to an MQTT broker until stopped."""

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
        self._topics = Topics(config.base_topic)
        self._publisher = StatePublisher(self._topics, qos=config.qos, retain=config.retain)
        panel = config.panel
        self._panel = DMPPanel(port=panel.port, timeout=panel.timeout)
        credentials = PanelCredentials(host=panel.host, account=panel.account, remote_key=panel.remote_key)
        self._supervisor = PanelSupervisor(self._panel, credentials, resync=self._resync, clock=self._clock)
        listener = config.listener
        self._listener = None if listener is None else DMPStatusServer(listener.host, listener.port)
        self._changes: asyncio.Queue[_Change] = asyncio.Queue()
        self._events: asyncio.Queue[ParsedEvent] = asyncio.Queue(EVENT_QUEUE)
        self._foreign_events = self._dropped_events = 0
        self._stopping = asyncio.Event()
        self._finished = asyncio.Event()
        self._running = False
        self._terminal: DMPError | None = None
        self._panel_calls: set[Awaitable[object]] = set()
        self._applied_during: list[list[ParsedEvent]] = []  # one list per refresh in flight

    async def run(self) -> None:
        """Run until :meth:`stop`, or until the panel refuses the key or account.

        Raises:
            ConfigError: If the Serial 3 listener cannot bind ``mqtt.listener`` (not a local address, or the port
                is in use); nothing else has started then.
            DMPAuthenticationError: If the panel refuses the login for good (wrong key or account); the bridge
                publishes ``offline`` and stops instead of retrying, so the key is never locked out.
        """
        self._running = True
        unsubscribe = self._supervisor.on_availability_change(self._on_availability)
        stopping = asyncio.create_task(self._stopping.wait())
        tasks: list[asyncio.Task[None]] = []
        try:
            await self._start_listener()  # first: a bind failure starts no broker connection and no panel session
            tasks.append(asyncio.create_task(self._stay_connected(), name="pydmp-mqtt-broker"))
            tasks.append(asyncio.create_task(self._panel_loop(), name="pydmp-mqtt-panel"))
            if self._listener is not None:
                tasks.append(asyncio.create_task(self._event_loop(), name="pydmp-mqtt-events"))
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

    async def _start_listener(self) -> None:
        listener, config = self._listener, self._config.listener
        if listener is None or config is None:
            return
        listener.subscribe(self._on_event)
        try:
            await listener.start()
        except OSError as exc:
            where = f"{config.host}:{config.port} ({type(exc).__name__})"
            raise ConfigError(f"Invalid config: cannot listen on 'mqtt.listener' {where}") from exc

    async def _shutdown(self, tasks: list[asyncio.Task[None]]) -> None:
        broker, others = tasks[:1], tasks[1:]
        if self._listener is not None:
            await self._listener.stop()
        await _cancel(others)
        await self._publisher.update(self._topics.availability, OFFLINE, force=True)
        while self._panel_calls:  # interrupted panel calls end first, so the logout below still goes out
            await asyncio.gather(*self._panel_calls, return_exceptions=True)
        await self._supervisor.stop()  # no await since the drain: no panel call can have started in between
        await _cancel(broker)

    async def _stay_connected(self) -> None:
        settings = broker_settings(self._config, self._topics)
        await stay_connected(self._factory, settings, self._publisher, self._clock)

    def _on_availability(self, availability: Availability, error: DMPError | None) -> None:
        self._changes.put_nowait((availability, error))

    def _on_event(self, event: ParsedEvent) -> None:
        if not account_matches(event.account, self._config.panel.account):  # before the queue: no slot taken
            self._foreign_events += 1
            _LOG.debug("Serial 3 event of another account dropped (%d so far)", self._foreign_events)
            return
        if self._events.full():
            self._events.get_nowait()
            self._dropped_events += 1
            if self._dropped_events & (self._dropped_events - 1) == 0:  # 1, 2, 4, ...: a flood cannot flood the log
                _LOG.warning("MQTT event queue full (%d): %d oldest events dropped", EVENT_QUEUE, self._dropped_events)
        self._events.put_nowait(event)

    async def _shielded[T](self, call: Coroutine[object, object, T]) -> T:
        """Await a panel call that a cancel cannot interrupt; :meth:`_shutdown` waits for it instead.

        A cancelled request closes the session (fail-closed), which would lose the logout.
        """
        future = asyncio.ensure_future(call)
        self._panel_calls.add(future)
        future.add_done_callback(self._panel_calls.discard)
        return await asyncio.shield(future)

    async def _refreshed(self) -> PanelSnapshot:
        """``refresh()``, shielded; Serial 3 events applied meanwhile are applied again over its older scan."""
        applied: list[ParsedEvent] = []
        self._applied_during.append(applied)
        try:
            snapshot = await self._shielded(self._panel.refresh())
        finally:
            self._applied_during.remove(applied)
        for event in applied:
            self._panel.apply_event(event)
        return snapshot

    async def _resync(self) -> None:
        self._changes.put_nowait(await self._refreshed())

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
                await self._shielded(self._supervisor.start())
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

    async def _refresh(self, *, force: bool) -> None:
        try:
            snapshot = await self._refreshed()
        except DMPError as exc:
            _LOG.warning("Panel refresh failed (%s); the supervisor reconnects a lost session", type(exc).__name__)
            return
        await self._publish_snapshot(snapshot, force=force)

    async def _publish_snapshot(self, snapshot: PanelSnapshot, *, force: bool) -> None:
        # Areas and zones from the live handles, read as each is published: never older than an event since.
        areas = (self._panel.area(area.number) for area in snapshot.areas)
        zones = (self._panel.zone(zone.number) for zone in snapshot.zones)
        for topic, payload in snapshot_payloads(self._topics, self._panel.identity, snapshot, areas=areas, zones=zones):
            await self._publisher.update(topic, payload, force=force)

    async def _event_loop(self) -> None:
        """Publish each event of the panel's account, then apply it (replays are not) and publish what changed."""
        while True:
            event = await self._events.get()
            await self._publisher.publish_event(encode_event(event))
            if not self._panel.apply_event(event):
                continue
            for applied in self._applied_during:
                applied.append(event)
            if event.category is DMPEventType.ARMING_STATUS and event.area_number is not None:
                area = self._panel.area(event.area_number)
                await self._publisher.update(self._topics.area(area.number), encode_area(area))
            elif event.zone_number is not None:
                zone = self._panel.zone(event.zone_number)
                await self._publisher.update(self._topics.zone(zone.number), encode_zone(zone))


async def _cancel(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks)
