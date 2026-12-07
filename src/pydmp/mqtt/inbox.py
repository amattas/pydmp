"""``EventInbox``: the Serial 3 events of the bridge's panel account, waiting to be published.

Serial 3 is unauthenticated (docs/protocol.md "Realtime events": a frame carries only an account and a CRC), so
another account's frame is dropped before it can take a slot; the account check is a consistency check, not
access control. The inbox is bounded: when full, the oldest event is dropped, like the listener's own queue.
"""

import asyncio
import logging
from typing import Final, final

from .. import ParsedEvent, account_matches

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

    async def get(self) -> ParsedEvent:
        """Wait for the oldest queued event and take it.

        Returns:
            The event.
        """
        return await self._events.get()
