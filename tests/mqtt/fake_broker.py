"""``FakeBroker``: an in-memory :class:`pydmp.mqtt.client.BrokerClient` that records what the bridge publishes."""

import asyncio
from dataclasses import dataclass
from typing import Self

from pydmp.mqtt.client import BrokerClient, BrokerConnectionError, BrokerSettings


@dataclass(frozen=True, slots=True)
class Published:
    """One publish the broker accepted."""

    topic: str
    payload: bytes
    qos: int
    retain: bool


class FakeBroker:
    """One broker and its connection: :meth:`connect` is the bridge's ``broker_factory``.

    ``publishes`` lists every accepted publish, ``retained`` the last retained payload per topic (including a
    fired last will), ``settings`` the settings of every connection attempt.
    """

    def __init__(self) -> None:
        self.publishes: list[Published] = []
        self.retained: dict[str, bytes] = {}
        self.settings: list[BrokerSettings] = []
        self._refusals = 0
        self._failing_publishes = 0
        self._connected = False
        self._lost = asyncio.Event()
        self._published = asyncio.Event()

    def connect(self, settings: BrokerSettings) -> BrokerClient:
        """The broker factory: record the settings and return this connection."""
        self.settings.append(settings)
        return self

    def fail_connects(self, count: int) -> None:
        """Refuse the next ``count`` connection attempts."""
        self._refusals = count

    def fail_publishes(self, count: int) -> None:
        """Fail the next ``count`` publishes, the connection staying up (an ack timeout or a full queue)."""
        self._failing_publishes = count

    def drop(self) -> None:
        """Lose the connection: fire the last will, end ``wait_closed`` and refuse every publish until reconnected."""
        if self._connected:
            self._connected = False
            will = self.settings[-1].will
            if will.retain:
                self.retained[will.topic] = will.payload
            self._lost.set()

    async def __aenter__(self) -> Self:
        if self._refusals:
            self._refusals -= 1
            raise BrokerConnectionError("connection refused")
        self._connected, self._lost = True, asyncio.Event()
        return self

    async def __aexit__(self, *exc: object) -> None:
        self._connected = False

    async def publish(
        self, topic: str, payload: bytes, *, qos: int, retain: bool
    ) -> None:
        await asyncio.sleep(0)
        if not self._connected:
            raise BrokerConnectionError("not connected")
        if self._failing_publishes:
            self._failing_publishes -= 1
            raise BrokerConnectionError("publish timed out")
        self.publishes.append(Published(topic, payload, qos, retain))
        if retain:
            self.retained[topic] = payload
        published, self._published = self._published, asyncio.Event()
        published.set()

    async def wait_closed(self) -> None:
        await self._lost.wait()

    def payloads(self, topic: str) -> list[bytes]:
        """Every payload published to ``topic``, oldest first."""
        return [message.payload for message in self.publishes if message.topic == topic]

    async def wait_for(
        self,
        topic: str,
        payload: bytes | None = None,
        *,
        count: int = 1,
        within: float = 2.0,
    ) -> None:
        """Wait until ``topic`` was published ``count`` times (with ``payload``, when given).

        Raises:
            TimeoutError: If that does not happen within ``within`` seconds.
        """
        async with asyncio.timeout(within):
            while sum(payload in (None, sent) for sent in self.payloads(topic)) < count:
                await self._published.wait()
