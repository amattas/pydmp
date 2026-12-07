"""``MqttBridge``: one supervised panel session published to an existing MQTT broker.

The supervisor's ``resync`` hook and availability callback only queue; one panel task publishes from that queue
and polls ``refresh()`` every ``poll.refresh`` s while available. Every publish goes through the ``StatePublisher``,
so a broker error never reaches the panel side. The bridge sends no wire request of its own, only ``refresh()``
(docs/protocol.md "Session": ``?WA``/``?WB``/``?WX`` share one cursor).
"""

import asyncio
import functools
import logging
from collections.abc import Awaitable, Coroutine
from typing import final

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
    ParsedEvent,
)
from .._config import ConfigError
from ..const.events import DMPEventType
from .client import AiomqttClient, BrokerFactory
from .config import MqttConfig
from .connection import broker_settings, stay_connected
from .inbox import EventInbox
from .payloads import OFFLINE, ONLINE, encode_area, encode_event, encode_zone, snapshot_payloads
from .state import StatePublisher
from .topics import Topics

_LOG = logging.getLogger(__name__)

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
        self._clock: Clock = clock or MonotonicClock()
        self._topics = Topics(config.base_topic)
        self._publisher = StatePublisher(self._topics, qos=config.qos, retain=config.retain)
        settings = broker_settings(config, self._topics)
        self._broker = functools.partial(stay_connected, broker_factory, settings, self._publisher, self._clock)
        panel = config.panel
        self._panel = DMPPanel(port=panel.port, timeout=panel.timeout)
        credentials = PanelCredentials(host=panel.host, account=panel.account, remote_key=panel.remote_key)
        self._supervisor = PanelSupervisor(self._panel, credentials, resync=self._resync, clock=self._clock)
        listener = config.listener
        self._listener = None if listener is None else DMPStatusServer(listener.host, listener.port)
        self._changes: asyncio.Queue[_Change] = asyncio.Queue()
        self._inbox = EventInbox(panel.account)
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
            DMPInvalidParameterError: If the key or account cannot be sent at all (a key over 8 bytes, an account
                that is not 1-5 digits); likewise terminal.
        """
        self._running = True
        unsubscribe = self._supervisor.on_availability_change(lambda *change: self._changes.put_nowait(change))
        stopping = asyncio.create_task(self._stopping.wait())
        tasks: list[asyncio.Task[None]] = []
        try:
            await self._start_listener()  # first: a bind failure starts no broker connection and no panel session
            tasks.append(asyncio.create_task(self._broker(), name="pydmp-mqtt-broker"))
            tasks.append(asyncio.create_task(self._panel_loop(), name="pydmp-mqtt-panel"))
            if self._listener is not None:
                tasks.append(asyncio.create_task(self._event_loop(), name="pydmp-mqtt-events"))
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

    async def _start_listener(self) -> None:
        listener, config = self._listener, self._config.listener
        if listener is None or config is None:
            return
        listener.subscribe(self._inbox.put)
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
        await self._supervisor.stop()  # it lets its own reconnect in flight finish too, then logs out
        await _cancel(broker)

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
            event = await self._inbox.get()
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
