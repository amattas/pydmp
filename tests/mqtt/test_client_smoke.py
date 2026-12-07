"""The aiomqtt adapter against a real broker (opt-in: ``PYDMP_MQTT_BROKER=host:port``; skipped otherwise)."""

import os
import socket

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
