"""The broker side of the bridge: the :class:`BrokerClient` protocol and its aiomqtt adapter.

This is the only module that imports the MQTT client library (ruff ``TID251`` bans it everywhere else).
"""

import asyncio
import contextlib
import logging
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, Self, final, override

import aiomqtt

_LOG = logging.getLogger(__name__)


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
        self._client = client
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
    async def wait_closed(self) -> None:
        """Return once the connection is lost (the bridge subscribes to nothing, so no message arrives).

        Raises:
            BrokerConnectionError: If not connected.
        """
        try:
            async for _message in self._connected().messages:
                continue
        except aiomqtt.MqttError:
            _LOG.debug("MQTT connection to %s:%d lost", self._settings.host, self._settings.port)

    def _connected(self) -> aiomqtt.Client:
        if self._client is None:
            raise BrokerConnectionError("not connected to the MQTT broker")
        return self._client
