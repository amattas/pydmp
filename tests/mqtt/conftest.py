"""Fixtures of the MQTT bridge tests: a bridge over ``FakePanel`` and ``FakeBroker`` with a gated ``ManualClock``."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
import yaml

from pydmp.mqtt.bridge import MqttBridge
from pydmp.mqtt.config import ListenerConfig, load_bridge_config
from pydmp.mqtt.topics import Topics
from pydmp.testing import S3Client
from tests.fakes import ManualClock
from tests.mqtt.fake_broker import FakeBroker

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Mapping
    from contextlib import AbstractAsyncContextManager
    from pathlib import Path

    from pydmp.testing import FakePanel, Scenario

BASE: str = "pydmp/00001"
POLL: float = 30.0
"""The default poll interval, the only 30 s wait: reconnect backoff waits 10, 20, 40, ... s."""


@dataclass
class Harness:
    """A running bridge and its fakes."""

    bridge: MqttBridge
    broker: FakeBroker
    fake: FakePanel
    clock: ManualClock
    topics: Topics
    run: asyncio.Task[None]

    async def until(self, predicate: Callable[[], object], within: float = 2.0) -> None:
        """Yield to the loop until ``predicate()`` holds; fail after ``within`` seconds."""
        async with asyncio.timeout(within):
            while not predicate():  # noqa: ASYNC110 -- polls fakes that signal nothing
                await asyncio.sleep(0.005)

    async def send_s3(self, *frames: bytes) -> None:
        """Send Serial 3 frames to the bridge's listener, as the panel does, and wait for their ACKs."""
        listener = self.bridge._listener
        assert listener is not None, "start the harness with listener=True"
        async with S3Client("127.0.0.1", listener.port) as client:
            replies = await client.send(b"".join(frames))
        assert len(replies) == len(frames)

    async def waiting(self, polls: int) -> None:
        """Wait until the panel task has started waiting for its ``polls``-th poll interval."""
        await self.until(lambda: self.clock.sleeps.count(POLL) >= polls)

    async def next_poll(self, polls: int) -> None:
        """Wait for the ``polls``-th poll interval to start, then let it pass (the next refresh runs)."""
        await self.waiting(polls)
        self.clock.advance(POLL)


type BridgeHarness = Callable[..., AbstractAsyncContextManager[Harness]]


@pytest.fixture
def bridge_harness(make_fake_panel: Callable[..., FakePanel], rate_limit_off: None, tmp_path: Path) -> BridgeHarness:
    """Start a bridge on a fake panel and a fake broker: ``async with bridge_harness(scenario) as h``.

    ``listener=True`` adds a Serial 3 listener on a free loopback port; ``key`` overrides the configured remote
    key; ``retain`` is ``mqtt.retain``; ``commands`` and ``ha_discovery`` are written to the ``mqtt.commands``
    and ``mqtt.ha_discovery`` sections (absent by default). The bridge is stopped on exit; a ``run()`` that
    already ended is left for the test to await.
    """
    del rate_limit_off

    @contextlib.asynccontextmanager
    async def start(
        scenario: Scenario | None = None,
        *,
        listener: bool = False,
        key: str | None = None,
        retain: bool = True,
        commands: Mapping[str, object] | None = None,
        ha_discovery: Mapping[str, object] | None = None,
    ) -> AsyncIterator[Harness]:
        fake = make_fake_panel(scenario)
        panel = {"host": fake.host, "port": fake.port, "account": fake.scenario.account, "timeout": 2.0}
        mqtt: dict[str, object] = {"broker": {"host": "broker.test"}, "retain": retain}
        if commands is not None:
            mqtt["commands"] = dict(commands)
        if ha_discovery is not None:
            mqtt["ha_discovery"] = dict(ha_discovery)
        path = tmp_path / "bridge.yaml"
        path.write_text(yaml.safe_dump({"panel": {**panel, "remote_key": key or fake.scenario.key}, "mqtt": mqtt}))
        config = load_bridge_config(path)
        if listener:
            config = dataclasses.replace(config, listener=ListenerConfig(host="127.0.0.1", port=0))
        clock, broker = ManualClock(gated=True), FakeBroker()
        bridge = MqttBridge(config, broker_factory=broker.connect, clock=clock)
        run = asyncio.create_task(bridge.run())
        try:
            yield Harness(bridge, broker, fake, clock, Topics(config.base_topic, config.ha_discovery.prefix), run)
        finally:
            await asyncio.wait_for(bridge.stop(), 5.0)  # bounded: a stop that never returns fails
            await asyncio.wait([run])
            if not run.cancelled():
                run.exception()  # retrieved: a test that expects run() to raise checks it itself

    return start
