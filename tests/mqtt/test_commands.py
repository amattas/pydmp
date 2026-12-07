"""Command topics of the MQTT bridge over ``FakePanel`` and ``FakeBroker``.

Each row publishes one command message to ``<base>/command/<name>`` as another broker client would, then checks
the request bodies the fake panel received after the bridge went online and the one (never retained) JSON
result on ``<base>/command/<name>/result``. A row that expects no result sends a barrier command afterwards (an
invalid ``sensor_reset``): commands are handled one at a time in arrival order, so once the barrier's result is
out the row's message has been handled.
"""

import dataclasses
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import cast

import pytest

import pydmp.mqtt.dispatch
from pydmp import Backoff, DMPPanel
from pydmp.mqtt.commands import BINDINGS, Binding, CommandName
from pydmp.safety import hazardous
from pydmp.testing import Scenario
from pydmp.wire import registry
from pydmp.wire.replies import Data
from pydmp.wire.spec import CommandSpec, Tier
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
    absent: tuple[bytes, ...] = ()  # attacker text (or a log line) that must reach no result and no log record
    drive: Drive = _inject
    patch: Callable[[pytest.MonkeyPatch], None] | None = None  # applied before the bridge is built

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


async def _offline(h: Harness, row: "Row") -> None:
    """Lose the panel session; the supervisor waits out its backoff on the gated clock, so it stays down."""
    h.fake.drop()
    await h.broker.wait_for(f"{BASE}/availability", b"offline", count=2)  # the first went out at connect
    await h.until(lambda: Backoff().initial in h.clock.sleeps)
    await _inject(h, row)


async def _lost(h: Harness, row: "Row") -> None:
    """Lose the panel session while the row's command waits for its reply (scripted: none comes)."""
    h.fake.script(row.requests[0].decode())
    await _inject(h, row)
    await h.until(lambda: any(request.endswith(row.requests[0] + b"\r") for request in h.fake.requests))
    h.fake.drop()


_FORGED = "x\n2026-12-06 INFO pydmp.mqtt.dispatch mqtt command disarm id=ha-1 -> ok" + "A" * 100


async def _retained(h: Harness, row: "Row") -> None:
    """The row's retained command, then a retained one whose topic level forges a log line."""
    await _inject(h, row)
    assert h.broker.inject(f"{BASE}/command/{_FORGED}", b"", retain=True)


async def _flood(h: Harness, row: "Row") -> None:
    """With ``queue_size: 1``: one command runs (held 0.5 s), one waits, the row's own message finds it full."""
    h.fake.delay("!E001", 0.5)
    assert h.broker.inject(_topic(row), b'{"id":"a"}')
    await h.until(lambda: any(request.endswith(b"!E001\r") for request in h.fake.requests))
    assert h.broker.inject(_topic(row), b'{"id":"b"}')
    await _inject(h, row)


async def _reconnected(h: Harness, row: "Row") -> None:
    """Lose the broker; after the reconnect the command subscription is back (a clean session drops it)."""
    h.broker.drop()
    await h.until(lambda: Backoff().initial in h.clock.sleeps)
    h.clock.advance(Backoff().initial)
    await h.until(lambda: len(h.broker.subscriptions) == 2)
    h.fake.script(row.requests[0].decode(), "+E")
    await _inject(h, row)


async def _unsubscribed(h: Harness, row: "Row") -> None:
    assert h.broker.subscriptions == []
    assert not h.broker.inject(_topic(row), row.body)  # no subscription matches: the broker delivers nothing


_PROBE: CommandSpec = CommandSpec(
    name="test_probe", template="?WS", tier=Tier.HAZARDOUS, expects=frozenset({Data}), reply_codes=frozenset({"WS"})
)


async def _probe(self: DMPPanel) -> Data:
    """A hazardous member sending the harmless ``?WS`` (as tests/test_safety.py's probe)."""
    return await self._require_session().expect_data(_PROBE.build())


def _bind_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register the probe spec and point ``sensor_reset`` at the hazardous ``DMPPanel.probe`` (not configured)."""
    monkeypatch.setattr(registry, "ALL_SPECS", (*registry.ALL_SPECS, _PROBE))
    monkeypatch.setattr(registry, "REGISTERED_SPEC_IDS", registry.REGISTERED_SPEC_IDS | {id(_PROBE)})
    monkeypatch.setattr(DMPPanel, "probe", hazardous(_PROBE)(_probe), raising=False)
    reset = BINDINGS[CommandName.SENSOR_RESET]
    probe = dataclasses.replace(reset, method="probe")
    monkeypatch.setitem(cast("dict[CommandName, Binding]", BINDINGS), CommandName.SENSOR_RESET, probe)


def _dispatcher_gate_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take the dispatcher's per-command gate away, leaving the panel's own ``@hazardous`` gate."""
    monkeypatch.setattr(pydmp.mqtt.dispatch, "tier_of", lambda _member: Tier.NORMAL)


_CLOCK = {"time": "2026-12-06T00:05:09"}
_SET_CLOCK = {"enabled": True, "hazardous": ["set_clock"]}
_HAZARDOUS_DISABLED = {"ok": False, "error": "hazardous_disabled"}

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
    pytest.param(Row("sensor_reset", b"", _OK, (b"!E001",), drive=_scripted(("!E001", "+E"))), id="sensor-reset"),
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
    # Get time ?EM then Set time !D: with no offset code the method echoes the zz of ?EM (scenario clock: 05) for
    # no shift; hh 12 for midnight, w 1 for Sunday (tests/test_safety.py HAZARDOUS_SAMPLES).
    pytest.param(
        Row("set_clock", _CLOCK, _OK, (b"?EMS0000000001", b"!D120509120626105"), commands=_SET_CLOCK),
        id="hazardous-enabled",
    ),
    # Not named in mqtt.commands.hazardous: refused before any byte, the clock read ?EM included.
    pytest.param(Row("set_clock", _CLOCK, _HAZARDOUS_DISABLED), id="hazardous-blocked"),
    # Defence in depth: with no hazardous command named, the panel is built with allow_hazardous off, so its
    # own gate refuses even when the dispatcher's gate is gone.
    pytest.param(Row("set_clock", _CLOCK, _HAZARDOUS_DISABLED, patch=_dispatcher_gate_off), id="hazardous-panel-gate"),
    # set_clock is named, so the panel itself allows hazardous commands: only the dispatcher's per-command gate
    # stops another hazardous member (the probe's ?WS never reaches the panel).
    pytest.param(
        Row("sensor_reset", b"", _HAZARDOUS_DISABLED, commands=_SET_CLOCK, patch=_bind_probe),
        id="hazardous-other-blocked",
    ),
    # The time is converted while parsing, before the gate; the bad value reaches no result and no log.
    pytest.param(
        Row("set_clock", {"time": "not-a-time"}, _invalid("time"), absent=(b"not-a-time",)), id="set-clock-bad-time"
    ),
    # The supervisor has lost the panel: answered at once by the availability check, nothing sent (so no
    # panel method failed: its warning is absent).
    pytest.param(
        Row(
            "zone_bypass",
            {"zone": 1},
            {"ok": False, "error": "unavailable"},
            drive=_offline,
            absent=(b"MQTT command not carried out",),
        ),
        id="unavailable",
    ),
    # The session is lost while the command waits for its reply: the method's connection error is unavailable.
    pytest.param(
        Row("zone_bypass", {"zone": 1}, {"ok": False, "error": "unavailable"}, (b"!X001",), drive=_lost),
        id="connection-lost",
    ),
    # Back-pressure: a full queue answers busy (with the payload's id) and runs nothing more.
    pytest.param(
        Row(
            "sensor_reset",
            {"id": "c"},
            {"ok": False, "error": "busy"},
            (b"!E001",),
            commands={"enabled": True, "queue_size": 1},
            drive=_flood,
        ),
        id="queue-full",
    ),
    # The command subscription is renewed after each broker reconnect.
    pytest.param(Row("sensor_reset", b"", _OK, (b"!E001",), drive=_reconnected), id="broker-reconnect"),
    # Read-only by default: no subscription, so nothing can run.
    pytest.param(Row("disarm", {"areas": [1]}, None, commands=None, drive=_unsubscribed), id="commands-disabled"),
    # Shape errors: the payload must be a JSON object of the command's keys with exact types (bool is not int).
    pytest.param(Row("zone_bypass", b"{", _invalid("payload")), id="not-json"),
    pytest.param(Row("zone_bypass", {"zone": True}, _invalid("zone")), id="bool-as-int"),
    # An unknown key is named, its value never echoed.
    pytest.param(
        Row("zone_bypass", {"zone": 1, "code": "1234"}, _invalid("code"), absent=(b"1234",)), id="unknown-field"
    ),
    # At most 1024 bytes, checked before decoding.
    pytest.param(Row("zone_bypass", b'{"zone":1}' + b" " * 1015, _invalid("payload")), id="oversize"),
    # A topic level that names no command is dropped: no result topic is built from attacker text.
    pytest.param(Row("initialize", b"", None), id="unknown-command"),
    # A retained command would run again on every reconnect: dropped, no result. Its topic level is logged
    # escaped and cut to 32 characters, so a level holding a newline forges no log line.
    pytest.param(
        Row("sensor_reset", b"", None, retain=True, drive=_retained, absent=(_FORGED[1:42].encode(), b"A" * 100)),
        id="retained",
    ),
]


@pytest.mark.parametrize("row", _ROWS)
async def test_command_topics(
    bridge_harness: BridgeHarness, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, row: Row
) -> None:
    caplog.set_level("DEBUG", logger="pydmp")
    if row.patch is not None:
        row.patch(monkeypatch)
    async with bridge_harness(Scenario(), commands=row.commands) as h:
        await h.broker.wait_for(f"{BASE}/availability", b"online")
        before = len(h.fake.requests)
        await row.drive(h, row)
        result_topic = f"{_topic(row)}/result"
        if row.result is None and h.broker.subscriptions:
            assert h.broker.inject(*_BARRIER)
            await h.broker.wait_for(f"{_BARRIER[0]}/result")
            results = [m for m in h.broker.publishes if m.topic.endswith("/result")]
            assert [json.loads(m.payload) for m in results] == [_BARRIER_RESULT]
        elif row.result is not None:
            await h.broker.wait_for(result_topic)
            expected = {"command": row.command, "id": row.request_id, **row.result}
            published = h.broker.payloads(result_topic)[0]
            assert json.loads(published) == expected
            assert Published(result_topic, published, 1, retain=False) in h.broker.publishes
        assert [request[6:-1] for request in h.fake.requests[before:]] == list(row.requests)
    for absent in row.absent:
        assert absent not in b"".join(m.payload for m in h.broker.publishes)
        assert absent.decode() not in caplog.text


_KEY = "S3CRETK1"
_CODE = "123456"


async def test_never_publishes_sensitive(bridge_harness: BridgeHarness, caplog: pytest.LogCaptureFixture) -> None:
    """Neither the remote key (config, ``!V2``) nor a code a client adds to a payload reaches a topic or a log."""
    caplog.set_level("DEBUG", logger="pydmp")
    rows = [row for param in _ROWS if (row := cast("Row", param.values[0])).result is not None and row.patch is None]
    messages = [(_topic(row), row.body) for row in rows if row.drive not in (_offline, _lost, _flood)]
    messages += [
        (f"{BASE}/command/zone_bypass", f'{{"zone":1,"code":"{_CODE}"}}'.encode()),  # what an HA template may add
        (f"{BASE}/command/zone_bypass", f'{{"zone":1,"code":"{_CODE}"'.encode()),  # a parse error over it
        (f"{BASE}/command/zone_bypass", f'{{"zone":1,"{_CODE}":true}}'.encode()),  # a code as an unknown key
        (f"{BASE}/command/arm", b'{"areas":[1]}'),  # scripted -CS below: a NAK
    ]
    commands = {"enabled": True, "hazardous": ["set_clock"], "queue_size": len(messages)}
    async with bridge_harness(Scenario(key=_KEY), commands=commands) as h:
        await h.broker.wait_for(f"{BASE}/availability", b"online")
        h.fake.script("!C01,NNN", "-CS" + _HALL)
        for topic, body in messages:
            assert h.broker.inject(topic, body)
        await h.until(lambda: sum(m.topic.endswith("/result") for m in h.broker.publishes) == len(messages))
    published = [(m.topic, m.payload) for m in h.broker.publishes]
    assert any(json.loads(payload).get("error") == "nak" for topic, payload in published if topic.endswith("/result"))
    for secret in (_KEY, _CODE):
        assert not [topic for topic, payload in published if secret in topic or secret.encode() in payload]
        assert secret not in caplog.text
