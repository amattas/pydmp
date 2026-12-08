"""The bridge's Serial 3 events: ``EventInbox`` (waiting to be published) and ``RefreshOverlay``.

Serial 3 is unauthenticated (docs/protocol.md "Realtime events": a frame carries only an account and a CRC), so
another account's frame is dropped before it can take a slot; the account check is a consistency check, not
access control. The inbox is bounded: when full, the oldest event is dropped, like the listener's own queue.
"""

import asyncio
import contextlib
import logging
from collections.abc import Iterator, ValuesView
from typing import Final, final

from .. import DMPStatusServer, ParsedEvent, account_matches
from .._config import ConfigError
from ..const.events import DMPEventType
from .config import ListenerConfig

_LOG = logging.getLogger(__name__)

EVENT_QUEUE: Final = 256
"""Serial 3 events held for publishing; when full the oldest is dropped."""


@final
class EventInbox:
    """A bounded queue of one panel account's Serial 3 events; :meth:`put` is the listener callback."""

    def __init__(self, account: str) -> None:
        """Create an empty inbox.

        Args:
            account: The panel account whose events are kept (compared as ``account_matches`` does).
        """
        self._account = account
        self._events: asyncio.Queue[ParsedEvent] = asyncio.Queue(EVENT_QUEUE)
        self._foreign = self._dropped = 0

    def qsize(self) -> int:
        """The number of events waiting."""
        return self._events.qsize()

    def put(self, event: ParsedEvent) -> None:
        """Queue ``event`` unless it is another account's; drop the oldest event when the inbox is full.

        Args:
            event: A dispatched Serial 3 event.
        """
        if not account_matches(event.account, self._account):
            self._foreign += 1
            _LOG.debug("Serial 3 event of another account dropped (%d so far)", self._foreign)
            return
        if self._events.full():
            self._events.get_nowait()
            self._dropped += 1
            if self._dropped & (self._dropped - 1) == 0:  # 1, 2, 4, ...: a flood cannot flood the log
                _LOG.warning(
                    "MQTT event queue full (%d): %d oldest events dropped",
                    EVENT_QUEUE,
                    self._dropped,
                )
        self._events.put_nowait(event)

    async def listen(self, listener: DMPStatusServer, config: ListenerConfig) -> None:
        """Take the events of ``listener``, then start it.

        Args:
            listener: The bridge's Serial 3 listener.
            config: Its ``mqtt.listener`` section, for the error message.

        Raises:
            ConfigError: If it cannot bind (not a local address, or the port is in use).
        """
        listener.subscribe(self.put)
        try:
            await listener.start()
        except OSError as exc:
            where = f"{config.host}:{config.port} ({type(exc).__name__})"
            raise ConfigError(f"Invalid config: cannot listen on 'mqtt.listener' {where}") from exc

    async def get(self) -> ParsedEvent:
        """Wait for the oldest queued event and take it.

        Returns:
            The event.
        """
        return await self._events.get()


@final
class RefreshOverlay:
    """The events applied while each refresh is in flight, to apply again over its older scan.

    ``apply_event`` sets an area's or zone's whole state, so only the last event per entity is kept: memory stays
    bounded by the panel's area and zone ranges, however many frames a peer sends during one slow refresh.
    """

    def __init__(self) -> None:
        """Create an overlay with no refresh in flight."""
        self._open: list[dict[tuple[bool, int], ParsedEvent]] = []

    @contextlib.contextmanager
    def during(self) -> Iterator[ValuesView[ParsedEvent]]:
        """Collect the events recorded until the block ends (blocks may overlap and end in any order).

        Yields:
            The collected events, the last per area or zone; read them after the block.
        """
        applied: dict[tuple[bool, int], ParsedEvent] = {}
        self._open.append(applied)
        try:
            yield applied.values()
        finally:
            self._open = [other for other in self._open if other is not applied]  # by identity: equal ones differ

    def record(self, event: ParsedEvent) -> None:
        """Record an applied event for every refresh in flight.

        Args:
            event: An event that changed an area (``Zq``) or a zone.
        """
        is_area = event.category is DMPEventType.ARMING_STATUS
        number = event.area_number if is_area else event.zone_number
        if number is not None:
            for applied in self._open:
                applied[is_area, number] = event
