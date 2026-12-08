"""The broker side of the bridge: the :class:`BrokerClient` protocol and its aiomqtt adapter.

This is the only module that imports the MQTT client library (ruff ``TID251`` bans it everywhere else).
"""

import asyncio
import contextlib
import logging
import ssl
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Final, Protocol, Self, final, override

import aiomqtt
from paho.mqtt.reasoncodes import ReasonCode

_LOG = logging.getLogger(__name__)

INBOX: Final = 64
"""Inbound messages held until the bridge reads them; more are dropped (the reader runs after each message)."""
MAX_INBOUND: Final = 4096
"""Longest inbound payload kept: the rest is cut at intake (still longer than any command payload accepted)."""
_SUBACK_FAILURE: Final = 0x80
"""The SUBACK return code that refuses a subscription (MQTT 3.1.1); MQTT 5 reason codes from it up refuse too."""


@dataclass(frozen=True, slots=True)
class Will:
    """The last will the broker publishes when the bridge's connection is lost uncleanly.

    Attributes:
        topic: The will topic.
        payload: The will payload.
        qos: Its QoS, 0-2.
        retain: Whether the broker retains it.
    """

    topic: str
    payload: bytes
    qos: int
    retain: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerSettings:
    """One broker connection's settings; neither the username nor the password appears in ``repr``.

    Attributes:
        host: Broker host.
        port: Broker port.
        client_id: MQTT client identifier.
        username: Login name, or ``None``.
        password: Login password, or ``None``.
        tls: The TLS context, or ``None`` for plain TCP.
        will: The last will.
        keepalive: MQTT keep-alive in seconds.
    """

    host: str
    port: int
    client_id: str
    username: str | None = field(repr=False)
    password: str | None = field(repr=False)
    tls: ssl.SSLContext | None
    will: Will
    keepalive: int = 60


@dataclass(frozen=True, slots=True, kw_only=True)
class InboundMessage:
    """One message the broker delivered on a subscribed topic; the payload never appears in ``repr``.

    Attributes:
        topic: The topic it was published to.
        payload: Its payload bytes (untrusted).
        retain: Whether the broker delivered it as a retained message.
    """

    topic: str
    payload: bytes = field(repr=False)
    retain: bool


class BrokerConnectionError(ConnectionError):
    """The broker cannot be reached, refused the connection, or the connection was lost.

    Deliberately not a ``DMPError``: no panel-side handler may take a broker outage for a panel outage.
    """


class BrokerClient(Protocol):
    """One broker connection, open for the ``async with`` block."""

    async def __aenter__(self) -> Self:
        """Connect.

        Raises:
            BrokerConnectionError: If the broker cannot be reached or refuses the connection.
        """
        ...

    async def __aexit__(self, *exc: object) -> None:
        """Disconnect cleanly (the broker does not publish the last will)."""
        ...

    async def publish(self, topic: str, payload: bytes, *, qos: int, retain: bool) -> None:
        """Publish one message.

        Raises:
            BrokerConnectionError: If the connection is lost or the publish is not acknowledged.
        """
        ...

    async def subscribe(self, topic_filter: str, *, qos: int) -> None:
        """Subscribe this connection to ``topic_filter`` (a clean session: gone after a reconnect).

        Raises:
            BrokerConnectionError: If the connection is lost or the subscription is not acknowledged.
        """
        ...

    def messages(self) -> AsyncIterator[InboundMessage]:
        """Every message delivered on a subscribed topic while :meth:`wait_closed` runs; ends with the connection."""
        ...

    async def wait_closed(self) -> None:
        """Return once the connection is lost."""
        ...


type BrokerFactory = Callable[[BrokerSettings], BrokerClient]
"""Builds one (not yet connected) broker connection from its settings."""


@final
class AiomqttClient(BrokerClient):
    """:class:`BrokerClient` over ``aiomqtt``."""

    def __init__(self, settings: BrokerSettings) -> None:
        """Create an unconnected client.

        Args:
            settings: Where and how to connect.
        """
        self._settings = settings
        self._client: aiomqtt.Client | None = None
        self._inbox: asyncio.Queue[InboundMessage | None] = asyncio.Queue()
        self._dropped = 0

    @override
    async def __aenter__(self) -> Self:
        """Connect, handing the broker the last will.

        Returns:
            This client.

        Raises:
            BrokerConnectionError: If the broker cannot be reached or refuses the connection.
        """
        s = self._settings
        will = aiomqtt.Will(s.will.topic, s.will.payload, s.will.qos, s.will.retain)
        client = aiomqtt.Client(
            s.host,
            s.port,
            identifier=s.client_id,
            username=s.username,
            password=s.password,
            will=will,
            tls_context=s.tls,
            keepalive=s.keepalive,
        )
        connect = asyncio.ensure_future(client.__aenter__())
        try:
            await asyncio.shield(connect)  # a cancelled aiomqtt connect leaves its socket open and the lock held
        except aiomqtt.MqttError as exc:
            raise BrokerConnectionError(f"cannot connect to the MQTT broker at {s.host}:{s.port}") from exc
        except asyncio.CancelledError:
            with contextlib.suppress(aiomqtt.MqttError):  # bounded by aiomqtt's own connect timeouts
                await connect
                await client.__aexit__(None, None, None)  # else its session and last will outlive the bridge
            raise
        self._client, self._inbox = client, asyncio.Queue()
        return self

    @override
    async def __aexit__(self, *exc: object) -> None:
        """Disconnect; a connection that is already broken is only logged."""
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await client.__aexit__(None, None, None)
        except aiomqtt.MqttError:
            _LOG.debug("MQTT disconnect from %s:%d was not clean", self._settings.host, self._settings.port)

    @override
    async def publish(self, topic: str, payload: bytes, *, qos: int, retain: bool) -> None:
        """Publish one message and wait for the broker's acknowledgement (QoS 1 and 2).

        Raises:
            BrokerConnectionError: If not connected, the connection is lost or the publish times out.
        """
        try:
            await self._connected().publish(topic, payload, qos=qos, retain=retain)
        except aiomqtt.MqttError as exc:
            raise BrokerConnectionError(f"publish to {self._settings.host}:{self._settings.port} failed") from exc

    @override
    async def subscribe(self, topic_filter: str, *, qos: int) -> None:
        """Subscribe and wait for the broker's acknowledgement.

        Raises:
            BrokerConnectionError: If not connected, the connection is lost, the subscribe times out or the
                broker refuses it (a SUBACK failure code, e.g. an ACL that denies the filter).
        """
        where = f"{self._settings.host}:{self._settings.port}"
        try:
            granted = await self._connected().subscribe(topic_filter, qos=qos)
        except aiomqtt.MqttError as exc:
            raise BrokerConnectionError(f"subscribe on {where} failed") from exc
        if any(_refused(code) for code in granted):
            raise BrokerConnectionError(f"subscribe on {where} refused by the broker")

    @override
    async def messages(self) -> AsyncIterator[InboundMessage]:
        """Yield what :meth:`wait_closed` reads, until the connection is lost."""
        inbox = self._inbox
        while (message := await inbox.get()) is not None:
            yield message

    @override
    async def wait_closed(self) -> None:
        """Read the connection's messages into :meth:`messages` until it is lost.

        aiomqtt hands over one socket read's messages without yielding, so this yields after each one: the
        reader takes it at once and the dispatcher's bounded queue, not this inbox, answers a burst (``busy``).
        At most ``INBOX`` messages wait and each payload is cut to ``MAX_INBOUND`` bytes.

        Raises:
            BrokerConnectionError: If not connected.
        """
        inbox = self._inbox
        try:
            async for message in self._connected().messages:
                if inbox.qsize() >= INBOX:
                    self._dropped += 1
                    _LOG.debug("MQTT inbox full: %d inbound messages dropped so far", self._dropped)
                    continue
                payload = message.payload
                data = bytes(payload[:MAX_INBOUND]) if isinstance(payload, bytes | bytearray) else b""
                inbox.put_nowait(InboundMessage(topic=message.topic.value, payload=data, retain=message.retain))
                await asyncio.sleep(0)
        except aiomqtt.MqttError:
            _LOG.debug("MQTT connection to %s:%d lost", self._settings.host, self._settings.port)
        finally:
            inbox.put_nowait(None)

    def _connected(self) -> aiomqtt.Client:
        if self._client is None:
            raise BrokerConnectionError("not connected to the MQTT broker")
        return self._client


def _refused(code: int | ReasonCode) -> bool:
    """Whether one SUBACK code refuses its filter."""
    return code.is_failure if isinstance(code, ReasonCode) else code >= _SUBACK_FAILURE
