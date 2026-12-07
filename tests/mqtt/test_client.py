"""The aiomqtt adapter's inbound path, over a stub ``aiomqtt.Client`` (no broker)."""

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import ClassVar, Self

import pytest

from pydmp.mqtt.client import MAX_INBOUND, AiomqttClient, BrokerConnectionError, BrokerSettings, InboundMessage, Will
from pydmp.mqtt.commands import MAX_PAYLOAD
from pydmp.mqtt.config import MAX_QUEUE

aiomqtt = pytest.importorskip("aiomqtt")  # reached only through the adapter's own import (TID251)

_TOPIC = "pydmp/00001/command/arm"
_BURST = MAX_QUEUE + 1  # more than any dispatcher queue: the overflow must reach it (busy), not vanish here


class _StubClient:
    """Delivers ``delivered`` in one burst (as aiomqtt does for one socket read), then loses the connection."""

    delivered: ClassVar[list[SimpleNamespace]] = []

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        return

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def subscribe(self, topic_filter: str, *, qos: int) -> None:
        raise aiomqtt.MqttError(f"SUBACK refused for {topic_filter} at qos {qos}")

    @property
    def messages(self) -> AsyncIterator[SimpleNamespace]:
        async def burst() -> AsyncIterator[SimpleNamespace]:
            for message in self.delivered:
                yield message  # no await in between: the queue aiomqtt drains holds them all
            raise aiomqtt.MqttError("connection lost")

        return burst()


def _message(index: int) -> SimpleNamespace:
    payload = b"x" * (2 * MAX_INBOUND) if index == 0 else b'{"areas":[%d]}' % index
    return SimpleNamespace(topic=SimpleNamespace(value=_TOPIC), payload=payload, retain=index % 2 == 1)


async def test_inbound_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every message of a burst reaches the reader (topic, payload, retain), cut to ``MAX_INBOUND``, then the end."""
    monkeypatch.setattr(aiomqtt, "Client", _StubClient)
    monkeypatch.setattr(_StubClient, "delivered", [_message(index) for index in range(_BURST)])
    will = Will(topic="pydmp/00001/availability", payload=b"offline", qos=1, retain=True)
    settings = BrokerSettings(host="b", port=1883, client_id="c", username=None, password=None, tls=None, will=will)

    async with AiomqttClient(settings) as client:
        with pytest.raises(BrokerConnectionError):
            await client.subscribe("pydmp/00001/command/+", qos=1)

        async def read() -> list[InboundMessage]:
            return [message async for message in client.messages()]

        reader = asyncio.create_task(read())
        await client.wait_closed()
        received = await asyncio.wait_for(reader, 1)  # wait_closed's end ends the iteration

    assert len(received) == _BURST
    assert received[1] == InboundMessage(topic=_TOPIC, payload=b'{"areas":[1]}', retain=True)
    assert received[2].retain is False
    # A cut payload is still longer than any command accepts, so it is still rejected as oversize.
    assert len(received[0].payload) == MAX_INBOUND > MAX_PAYLOAD
