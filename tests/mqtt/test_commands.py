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


_OK: Mapping[str, object] = {"ok": True}
_HALL = "003" + "HALL MOTION".ljust(16)


def _nak(code: str, text: str, **fields: object) -> dict[str, object]:
    return {"ok": False, "error": "nak", "code": code, "text": text, **fields}


def _scripted(*script: tuple[str, ...]) -> Drive:
    """Script the fake panel's replies (``(prefix, reply…)``), then publish the row's command."""

    async def drive(h: Harness, row: "Row") -> None:
        for prefix, *replies in script:
            h.fake.script(prefix, *replies)
        await _inject(h, row)

    return drive


_ROWS = [
    # Arm !C: always 3 flags; +CB = armed with zones bypassed.
    pytest.param(
        Row(
            "arm",
            {"areas": [1, 2], "bypass": True},
            {**_OK, "ack": "+CB"},
            (b"!C0102,YNN",),
            drive=_scripted(("!C0102,YNN", "+CB")),
        ),
        id="arm-bypass",
    ),
    # Arm !C, Status tokens: -CS + faulted zone rows; nothing armed.
    pytest.param(
        Row(
            "arm",
            {"areas": [1]},
            _nak("-CS", "Unable to arm.", faulted_zones=[{"zone": 3, "name": "HALL MOTION"}]),
            (b"!C01,NNN",),
            drive=_scripted(("!C01,NNN", "-CS" + _HALL)),
        ),
        id="arm-refused",
    ),
    # Disarm !O.
    pytest.param(Row("disarm", {"areas": [1]}, _OK, (b"!O01",), drive=_scripted(("!O01", "+O"))), id="disarm"),
    # Disarm !O: -OO = Remote Disarm turned off in the panel.
    pytest.param(
        Row(
            "disarm",
            {"areas": [1]},
            _nak("-OO", "Command disabled in panel."),
            (b"!O01",),
            drive=_scripted(("!O01", "-OO")),
        ),
        id="disarm-disabled",
    ),
    # Zone bypass !X<ZZZ>; a valid id is echoed.
    pytest.param(
        Row("zone_bypass", {"zone": 12, "id": "ha-1"}, _OK, (b"!X012",), drive=_scripted(("!X012", "+X"))),
        id="zone-bypass",
    ),
    # Zone reset !Y<ZZZ>.
    pytest.param(
        Row("zone_restore", {"zone": 12}, _OK, (b"!Y012",), drive=_scripted(("!Y012", "+Y"))), id="zone-restore"
    ),
    # Outputs !Q<SSS><M>: door selector, mode name -> letter.
    pytest.param(Row("output_set", {"output": "D01", "mode": "steady"}, _OK, (b"!QD01S",)), id="output-set"),
    # Sensor reset !E001; an empty payload is {}.
    pytest.param(
        Row("sensor_reset", b"", _OK, (b"!E001",), drive=_scripted(("!E001", "+E"))), id="sensor-reset"
    ),
    # Door access !J<NN>.
    pytest.param(Row("door_access", {"door": 3}, _OK, (b"!J03",)), id="door-access"),
    # Outputs !Q (Alarm silence): !Q000O.
    pytest.param(Row("silence_alarm", b"", _OK, (b"!Q000O",)), id="silence-alarm"),
    # A panel status gate answers -- (generic reject).
    pytest.param(
        Row("arm", {"areas": [1]}, {"ok": False, "error": "rejected"}, (b"!C01,NNN",), drive=_scripted(("!C01", "--"))),
        id="rejected",
    ),
    # Door access: never !J00; the method's CommandSpec.build refuses door 0 before a byte is sent, and the
    # result has no field (only shape errors name one).
    pytest.param(Row("door_access", {"door": 0}, {"ok": False, "error": "invalid_payload"}), id="field-reject"),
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
