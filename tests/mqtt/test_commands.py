"""Command topics of the MQTT bridge over ``FakePanel`` and ``FakeBroker``.

Each row publishes one command message to ``<base>/command/<name>`` as another broker client would, then checks
the request bodies the fake panel received after the bridge went online and the one (never retained) JSON
result on ``<base>/command/<name>/result``. A row that expects no result sends a barrier command afterwards (an
invalid ``sensor_reset``): commands are handled one at a time in arrival order, so once the barrier's result is
out the row's message has been handled.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

import pytest

from pydmp.testing import Scenario
from tests.mqtt.conftest import BASE, BridgeHarness, Harness
from tests.mqtt.fake_broker import Published

type Drive = Callable[[Harness, "Row"], Awaitable[None]]

_ON: Mapping[str, object] = {"enabled": True}
_BARRIER = (f"{BASE}/command/sensor_reset", b"[]")
_BARRIER_RESULT = {"command": "sensor_reset", "id": None, "ok": False, "error": "invalid_payload", "field": "payload"}


def _topic(row: "Row") -> str:
    return f"{BASE}/command/{row.command}"


async def _inject(h: Harness, row: "Row") -> None:
    assert h.broker.inject(_topic(row), row.body, retain=row.retain)


@dataclass(frozen=True)
class Row:
    """One command message, the request bodies it must add, and its result (``None``: nothing published)."""

    command: str
    payload: Mapping[str, object] | bytes
    result: Mapping[str, object] | None
    requests: tuple[bytes, ...] = ()
    commands: Mapping[str, object] | None = field(default_factory=lambda: _ON)
    retain: bool = False
    absent: bytes | None = None  # text of the payload that must reach no result and no log record
    drive: Drive = _inject

    @property
    def body(self) -> bytes:
        return self.payload if isinstance(self.payload, bytes) else json.dumps(self.payload).encode()

    @property
    def request_id(self) -> object:
        return None if isinstance(self.payload, bytes) else self.payload.get("id")


def _invalid(name: str) -> dict[str, object]:
    return {"ok": False, "error": "invalid_payload", "field": name}


_ROWS = [
    # Shape errors: the payload must be a JSON object of the command's keys with exact types (bool is not int).
    pytest.param(Row("zone_bypass", b"{", _invalid("payload")), id="not-json"),
    pytest.param(Row("zone_bypass", {"zone": True}, _invalid("zone")), id="bool-as-int"),
    # An unknown key is named, its value never echoed.
    pytest.param(Row("zone_bypass", {"zone": 1, "code": "1234"}, _invalid("code"), absent=b"1234"), id="unknown-field"),
    # At most 1024 bytes, checked before decoding.
    pytest.param(Row("zone_bypass", b'{"zone":1}' + b" " * 1015, _invalid("payload")), id="oversize"),
    # A topic level that names no command is dropped: no result topic is built from attacker text.
    pytest.param(Row("initialize", b"", None), id="unknown-command"),
    # A retained command would run again on every reconnect: dropped, no result.
    pytest.param(Row("sensor_reset", b"", None, retain=True), id="retained"),
]


@pytest.mark.parametrize("row", _ROWS)
async def test_command_topics(bridge_harness: BridgeHarness, caplog: pytest.LogCaptureFixture, row: Row) -> None:
    caplog.set_level("DEBUG", logger="pydmp")
    async with bridge_harness(Scenario(), commands=row.commands) as h:
        await h.broker.wait_for(f"{BASE}/availability", b"online")
        before = len(h.fake.requests)
        await row.drive(h, row)
        result_topic = f"{_topic(row)}/result"
        if row.result is None:
            assert h.broker.inject(*_BARRIER)
            await h.broker.wait_for(f"{_BARRIER[0]}/result")
            results = [m for m in h.broker.publishes if m.topic.endswith("/result")]
            assert [json.loads(m.payload) for m in results] == [_BARRIER_RESULT]
        else:
            await h.broker.wait_for(result_topic)
            expected = {"command": row.command, "id": row.request_id, **row.result}
            published = h.broker.payloads(result_topic)[0]
            assert json.loads(published) == expected
            assert Published(result_topic, published, 1, retain=False) in h.broker.publishes
        assert [request[6:-1] for request in h.fake.requests[before:]] == list(row.requests)
    if row.absent is not None:
        assert row.absent not in b"".join(m.payload for m in h.broker.publishes)
        assert row.absent.decode() not in caplog.text
