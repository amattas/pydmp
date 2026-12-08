"""``StatePublisher``: the bridge's only path to the broker, with the last payload of every retained topic.

Every retained topic is cached, connected or not: :meth:`StatePublisher.update` publishes only when the bytes
changed (or when forced), and :meth:`StatePublisher.serve` republishes the whole cache after every broker
(re)connect, state first and ``availability`` last. A failed publish never raises to the caller: it marks the
connection lost, so only the broker loop sees a broker outage.
"""

import asyncio
import contextlib
import logging
from typing import final

from .client import BrokerClient, BrokerConnectionError
from .payloads import OFFLINE
from .topics import Topics

_LOG = logging.getLogger(__name__)


@final
class StatePublisher:
    """Publish retained state on change and the event stream, through whichever broker connection is up."""

    def __init__(self, topics: Topics, *, qos: int, retain: bool) -> None:
        """Create a publisher with ``availability`` cached as ``offline`` and no connection.

        Args:
            topics: The bridge's topics.
            qos: QoS of every publish.
            retain: Whether state and availability are retained (events never are).
        """
        self._topics, self._qos, self._retain = topics, qos, retain
        self._cache: dict[str, bytes] = {topics.availability: OFFLINE}
        self._unsent: set[str] = {topics.availability}
        self._client: BrokerClient | None = None
        self._lost = asyncio.Event()
        self._dropped_events = 0

    def cached(self, topic: str) -> bytes | None:
        """The last payload of a retained topic, published or not (``None`` when never set).

        Args:
            topic: The topic.

        Returns:
            The payload, or ``None``.
        """
        return self._cache.get(topic)

    @property
    def retain(self) -> bool:
        """Whether state and availability are retained."""
        return self._retain

    def delivered(self, topic: str) -> bool:
        """Whether a retained topic's cached payload has reached the broker since it was cached.

        Args:
            topic: The topic.

        Returns:
            ``False`` while the cached payload waits for a broker (never set counts as not delivered).
        """
        return topic in self._cache and topic not in self._unsent

    async def update(self, topic: str, payload: bytes, *, force: bool = False) -> bool:
        """Cache a retained topic's payload and publish it if it changed (or ``force``) and a broker is up.

        Args:
            topic: The topic.
            payload: Its new payload.
            force: Publish even when the payload is unchanged.

        Returns:
            Whether it was published.
        """
        if not force and self._cache.get(topic) == payload:
            return False
        self._cache[topic] = payload
        self._unsent.add(topic)
        return await self._send_cached(topic)

    async def publish_event(self, payload: bytes) -> bool:
        """Publish one Serial 3 event, never retained; while no broker is up it is dropped (counted).

        Args:
            payload: The event payload.

        Returns:
            Whether it was published.
        """
        if await self._send(self._topics.event, payload, retain=False):
            return True
        self._dropped_events += 1
        _LOG.debug(
            "event not published (no broker connection): %d dropped so far",
            self._dropped_events,
        )
        return False

    async def publish(self, topic: str, payload: bytes) -> bool:
        """Publish one message that is neither cached nor retained (a command result); dropped while offline.

        Args:
            topic: The topic.
            payload: The payload.

        Returns:
            Whether it was published.
        """
        return await self._send(topic, payload, retain=False)

    async def serve(self, client: BrokerClient) -> None:
        """Publish through ``client`` until its connection is lost: republish the cache first.

        When a publish failed while the connection may still be up (an ack timeout, a full queue), ``offline`` is
        published once more before returning: the caller then disconnects cleanly, which fires no last will.

        Args:
            client: A connected broker client.
        """
        self._client, self._lost = client, asyncio.Event()
        try:
            await self.republish_all()
            closed = asyncio.ensure_future(client.wait_closed())
            lost = asyncio.ensure_future(self._lost.wait())
            try:
                await asyncio.wait({closed, lost}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                closed.cancel()
                lost.cancel()
            if self._lost.is_set():  # a failed publish: the clean disconnect that follows fires no last will
                with contextlib.suppress(BrokerConnectionError):
                    await client.publish(self._topics.availability, OFFLINE, qos=self._qos, retain=self._retain)
        finally:
            self._client = None

    async def republish_all(self) -> None:
        """Publish every cached topic: state first, ``availability`` last; stop at the first failure."""
        availability = self._topics.availability
        topics = [topic for topic in self._cache if topic != availability]
        for topic in [*topics, availability]:
            if not await self._send_cached(topic):
                return

    async def _send_cached(self, topic: str) -> bool:
        payload = self._cache[topic]
        sent = await self._send(topic, payload, retain=self._retain)
        if sent and self._cache[topic] is payload:  # not replaced while it was on its way
            self._unsent.discard(topic)
        return sent

    async def _send(self, topic: str, payload: bytes, *, retain: bool) -> bool:
        client, lost = self._client, self._lost  # a late failure marks only the connection it was sent on
        if client is None or lost.is_set():
            return False
        try:
            await client.publish(topic, payload, qos=self._qos, retain=retain)
        except BrokerConnectionError as exc:
            _LOG.debug("publish topic=%s failed: %s", topic, exc)
            lost.set()
            return False
        _LOG.debug("publish topic=%s bytes=%d", topic, len(payload))
        return True
