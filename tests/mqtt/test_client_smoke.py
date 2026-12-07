"""The aiomqtt adapter: against a real broker (opt-in: ``PYDMP_MQTT_BROKER=host:port``), and its cancel handling."""

import asyncio
import os
import socket
from typing import Self

import pytest

from pydmp.mqtt.client import AiomqttClient, BrokerConnectionError, BrokerSettings, Will


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


@pytest.mark.broker
async def test_broker_adapter_smoke() -> None:
    target = os.environ.get("PYDMP_MQTT_BROKER")
    if not target:
        pytest.skip("set PYDMP_MQTT_BROKER=host:port to run the adapter against a real broker")
    host, _, port = target.rpartition(":")
    will = Will(topic="pydmp-smoke/availability", payload=b"offline", qos=1, retain=True)
    settings = BrokerSettings(
        host=host, port=int(port), client_id="pydmp-smoke", username=None, password=None, tls=None, will=will
    )

    async with AiomqttClient(settings) as client:  # the broker accepted the connection and its LWT
        await client.publish("pydmp-smoke/availability", b"online", qos=1, retain=True)
        await client.publish("pydmp-smoke/event", b"{}", qos=0, retain=False)

    closed = BrokerSettings(
        host="127.0.0.1",
        port=_closed_port(),
        client_id="pydmp-smoke",
        username=None,
        password=None,
        tls=None,
        will=will,
    )
    with pytest.raises(BrokerConnectionError):
        async with AiomqttClient(closed):
            pass


class _HeldHandshake:
    """An ``aiomqtt.Client`` whose connect ends only on ``done``, as a handshake a cancel does not stop."""

    def __init__(self) -> None:
        self.entered, self.done, self.closed = asyncio.Event(), asyncio.Event(), False

    async def __aenter__(self) -> Self:
        self.entered.set()
        await self.done.wait()
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True


async def test_cancelled_connect_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel during the broker handshake lets it end, then disconnects: no session is left open behind it.

    A session left open would keep answering PINGREQ under the bridge's client id, and its last will would
    overwrite a later bridge's ``online`` when that bridge takes the client id over.
    """
    handshake = _HeldHandshake()
    monkeypatch.setattr("pydmp.mqtt.client.aiomqtt.Client", lambda *_args, **_kwargs: handshake)
    will = Will(topic="t/availability", payload=b"offline", qos=1, retain=True)
    settings = BrokerSettings(
        host="broker.test", port=1883, client_id="c", username=None, password=None, tls=None, will=will
    )
    connect = asyncio.ensure_future(AiomqttClient(settings).__aenter__())
    await asyncio.wait_for(handshake.entered.wait(), 1.0)
    connect.cancel()
    await asyncio.sleep(0)
    handshake.done.set()
    with pytest.raises(asyncio.CancelledError):
        await connect
    assert handshake.closed
