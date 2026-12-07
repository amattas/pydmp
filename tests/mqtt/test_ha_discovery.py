"""Home Assistant MQTT discovery: the alarm-panel state rule, payloads, command routing and lifecycle."""

import asyncio
import dataclasses
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pydmp import AreaInfo, AreaState, DMPPanel, __version__
from pydmp.mqtt import ha_publisher
from pydmp.mqtt.config import MqttConfig, load_bridge_config
from pydmp.mqtt.ha_config import AlarmPanelConfig
from pydmp.mqtt.ha_discovery import HaAlarmState, alarm_panel_state, build_device_config
from pydmp.mqtt.topics import Topics
from pydmp.testing import FakeArea, FakeOutput, FakePanel, FakeZone, Scenario
from pydmp.testing.s3 import s3_body, s3_frame
from pydmp.testing.scenario import DEFAULT_AREAS
from tests.mqtt.conftest import BASE, POLL, BridgeHarness, Harness
from tests.mqtt.fake_broker import Published

# The HSA example of the MQTT guide: Home arms 01, Sleep 0102, Away 010203 (docs/protocol.md "Arm !C").
_HOUSE = AlarmPanelConfig(
    id="house",
    name="House",
    areas=(1, 2, 3),
    modes={
        "armed_home": frozenset({1}),
        "armed_night": frozenset({1, 2}),
        "armed_away": frozenset({1, 2, 3}),
    },
    fallback_state="armed_custom_bypass",
)


def _area(number: int, *, armed: bool, alarm: bool = False) -> AreaInfo:
    state = AreaState.ARMED if armed else AreaState.DISARMED
    return AreaInfo(
        number=number,
        name=f"AREA {number}",
        state=state,
        in_alarm=alarm,
        in_schedule=False,
        late=False,
    )


@pytest.mark.parametrize(
    ("armed", "alarm", "present", "expected"),
    [
        # Area 4 is armed in every row and covered by no mode: it never changes the panel's state.
        pytest.param(set(), None, (1, 2, 3, 4), "disarmed", id="disarmed"),
        pytest.param({1}, None, (1, 2, 3, 4), "armed_home", id="exact-home"),
        # Exact set equality: {1, 2, 3} also contains home's and night's sets, and is away.
        pytest.param({1, 2, 3}, None, (1, 2, 3, 4), "armed_away", id="exact-away-not-subset"),
        pytest.param({2}, None, (1, 2, 3, 4), "armed_custom_bypass", id="no-mode-fallback"),
        pytest.param({1}, 1, (1, 2, 3, 4), "triggered", id="alarm-flag-triggered"),
        # A covered area the refresh did not list: the state is unknown, nothing is published.
        pytest.param({1}, None, (1, 2, 4), None, id="covered-area-absent"),
    ],
)
def test_alarm_panel_state(
    armed: set[int],
    alarm: int | None,
    present: tuple[int, ...],
    expected: HaAlarmState | None,
) -> None:
    areas = {n: _area(n, armed=n in armed or n == 4, alarm=n == alarm) for n in present}
    assert alarm_panel_state(_HOUSE, areas) == expected


_GOLDEN = Path(__file__).parent.parent / "data" / "ha_discovery"
_HSA_PANEL = (
    "{id: house, name: House, areas: [1, 2, 3], fallback_state: armed_custom_bypass,"
    " modes: {armed_home: [1], armed_night: [1, 2], armed_away: [1, 2, 3]}}"
)


def _config(tmp_path: Path, fake: FakePanel, mqtt: str) -> MqttConfig:
    scenario = fake.scenario
    panel = f"panel:\n  host: {fake.host}\n  port: {fake.port}\n  account: '{scenario.account}'\n"
    path = tmp_path / "bridge.yaml"
    path.write_text(f"{panel}  remote_key: {scenario.key}\nmqtt:\n  broker:\n    host: b\n{mqtt}")
    return load_bridge_config(path)


@pytest.mark.parametrize(
    ("golden", "scenario", "mqtt"),
    [
        # Commands off (the default): every entity read-only, no button, no command_topic anywhere. Zone 2 is
        # bypassed (X hides its electrical state: unknown, never closed), zone 3 and output 002 are unnamed,
        # the door D01 has no component, and wireless ('-' in ?WS) is not used, so it has none either.
        pytest.param(
            "minimal",
            Scenario(
                zones=(
                    FakeZone(1, "FRONT DOOR"),
                    FakeZone(2, "BACK DOOR", status="X"),
                    FakeZone(3, "", area=2),
                ),
                outputs=(
                    FakeOutput("001", "SIREN"),
                    FakeOutput("002"),
                    FakeOutput("D01", "STRIKE"),
                ),
                system="---N-TN-NN---N",
            ),
            "  ha_discovery:\n    enabled: true\n",
            id="minimal",
        ),
        # Commands on, with the hazardous set_clock opted in: switches, the two buttons and the configured
        # alarm panel appear, nothing hazardous does, and no component carries a code.
        pytest.param(
            "hsa",
            Scenario(areas=(*DEFAULT_AREAS, FakeArea(3, "GARAGE")), system="-----NN-------"),
            "  commands:\n    enabled: true\n    hazardous: [set_clock]\n"
            "  ha_discovery:\n    enabled: true\n    device_name: Home alarm\n"
            f"    zone_device_classes: {{1: door, 3: motion}}\n    alarm_panels: [{_HSA_PANEL}]\n",
            id="hsa",
        ),
    ],
)
async def test_ha_discovery_payloads(
    make_fake_panel: Callable[..., FakePanel],
    rate_limit_off: None,
    tmp_path: Path,
    *,
    golden: str,
    scenario: Scenario,
    mqtt: str,
) -> None:
    del rate_limit_off
    fake = make_fake_panel(scenario)
    config = _config(tmp_path, fake, mqtt)
    panel = DMPPanel(port=fake.port)
    await panel.connect(fake.host, scenario.account, scenario.key)
    try:
        snapshot, identity = await panel.refresh(), panel.identity
    finally:
        await panel.disconnect()
    topics = Topics(config.base_topic, ha_prefix=config.ha_discovery.prefix)
    built = build_device_config(
        identity,
        snapshot,
        config.ha_discovery,
        topics,
        qos=config.qos,
        commands_enabled=config.commands.enabled,
    )
    expected = json.loads((_GOLDEN / f"{golden}.json").read_text().replace("PYDMP_VERSION", __version__))
    assert built == expected


_ON: Mapping[str, object] = {"enabled": True}
_THREE_AREAS = Scenario(areas=(*DEFAULT_AREAS, FakeArea(3, "GARAGE")))
_HOME = Scenario(areas=(FakeArea(1, DEFAULT_AREAS[0].name, armed=True), *_THREE_AREAS.areas[1:]))
_ALARMED = Scenario(
    areas=(
        FakeArea(1, DEFAULT_AREAS[0].name, armed=True, alarm=True),
        *_THREE_AREAS.areas[1:],
    )
)
_HOUSE_SET = f"{BASE}/ha/alarm/house/set"
_BARRIER = (
    f"{BASE}/command/sensor_reset",
    b"[]",
)  # an invalid command: its result follows every earlier message


def _ha(**arm_flags: bool) -> dict[str, object]:
    house = {
        "id": "house",
        "name": "House",
        "areas": [1, 2, 3],
        "modes": {"armed_home": [1], "armed_night": [1, 2], "armed_away": [1, 2, 3]},
        "fallback_state": "armed_custom_bypass",
        "arm_flags": arm_flags,
    }
    return {"enabled": True, "alarm_panels": [house]}


@dataclass(frozen=True)
class CommandRow:
    """One HA command message, the replies scripted for it, the request bodies and the result it must add."""

    topic: str
    payload: bytes
    requests: tuple[bytes, ...] = ()
    result: tuple[str, Mapping[str, object]] | None = None  # (command, result fields); None: no result at all
    ha_discovery: Mapping[str, object] = field(default_factory=_ha)
    script: tuple[tuple[str, str], ...] = ()
    retain: bool = False


_ARM_OK = {"id": "ha:house", "ok": True, "ack": "+C"}


@pytest.mark.parametrize(
    "row",
    [
        # "Arm !C": Home is area 01; flags <B><F><I> default NNN (refuse on a fault).
        pytest.param(
            CommandRow(
                _HOUSE_SET,
                b"ARM_HOME",
                (b"!C01,NNN",),
                ("arm", _ARM_OK),
                script=(("!C01,NNN", "+C"),),
            ),
            id="arm-home",
        ),
        # Away is 010203 (areas concatenated 2-digit); arm_flags.bypass sets B; +CB = armed with zones bypassed.
        pytest.param(
            CommandRow(
                _HOUSE_SET,
                b"ARM_AWAY",
                (b"!C010203,YNN",),
                ("arm", {**_ARM_OK, "ack": "+CB"}),
                _ha(bypass=True),
                (("!C010203,YNN", "+CB"),),
            ),
            id="arm-away-bypass",
        ),
        # "Disarm !O": every covered area.
        pytest.param(
            CommandRow(
                _HOUSE_SET,
                b"DISARM",
                (b"!O010203",),
                ("disarm", {"id": "ha:house", "ok": True}),
                script=(("!O010203", "+O"),),
            ),
            id="disarm",
        ),
        # A mode the panel does not configure, HA's TRIGGER and garbage: dropped with a warning, no result.
        pytest.param(CommandRow(_HOUSE_SET, b"ARM_VACATION"), id="unconfigured-mode"),
        pytest.param(CommandRow(_HOUSE_SET, b"TRIGGER"), id="trigger"),
        pytest.param(CommandRow(_HOUSE_SET, "ARM_HOMEé".encode() * 3 + b"!!!"), id="garbage"),
        # The dispatcher drops a retained command (it would run again on every reconnect).
        pytest.param(CommandRow(_HOUSE_SET, b"DISARM", retain=True), id="retained"),
        # A bypass switch's one topic: ON -> zone_bypass (!X<ZZZ>), OFF -> zone_restore (!Y<ZZZ>).
        pytest.param(
            CommandRow(
                f"{BASE}/ha/zone/1/bypass/set",
                b"ON",
                (b"!X001",),
                ("zone_bypass", {"id": "ha:zone_1_bypass", "ok": True}),
                script=(("!X001", "+X"),),
            ),
            id="zone-bypass-on",
        ),
        pytest.param(
            CommandRow(
                f"{BASE}/ha/zone/1/bypass/set",
                b"OFF",
                (b"!Y001",),
                ("zone_restore", {"id": "ha:zone_1_bypass", "ok": True}),
                script=(("!Y001", "+Y"),),
            ),
            id="zone-bypass-off",
        ),
        # The zone level must be 1-3 digits: no command is built from other text.
        pytest.param(
            CommandRow(f"{BASE}/ha/zone/x1/bypass/set", b"ON"),
            id="zone-level-not-digits",
        ),
    ],
)
async def test_alarm_panel_commands(bridge_harness: BridgeHarness, row: CommandRow) -> None:
    async with bridge_harness(_THREE_AREAS, commands=_ON, ha_discovery=row.ha_discovery) as h:
        await h.broker.wait_for(f"{BASE}/availability", b"online")
        for prefix, reply in row.script:
            h.fake.script(prefix, reply)
        before = len(h.fake.requests)
        assert h.broker.inject(row.topic, row.payload, retain=row.retain)
        if row.result is None:
            assert h.broker.inject(*_BARRIER)
            await h.broker.wait_for(f"{_BARRIER[0]}/result")
            assert [m.topic for m in h.broker.publishes if m.topic.endswith("/result")] == [f"{_BARRIER[0]}/result"]
        else:
            command, fields = row.result
            await h.broker.wait_for(f"{BASE}/command/{command}/result")
            published = h.broker.payloads(f"{BASE}/command/{command}/result")
            assert [json.loads(payload) for payload in published] == [{"command": command, **fields}]
        commands = [request[6:-1] for request in h.fake.requests[before:] if request[6:7] == b"!"]  # not a refresh
        assert commands == list(row.requests)


_DEVICE = "homeassistant/device/pydmp_000b9402c5a9/config"
_JITTER = 2.5  # the patched jitter: half of the default 5 s maximum


def _cmps(payload: bytes) -> dict[str, object]:
    components: dict[str, object] = json.loads(payload)["cmps"]
    return components


async def _birth(h: Harness, *payloads: bytes) -> None:
    """HA publishes on its birth topic; then the scheduled jitter delay passes, and exactly one delay ran."""
    await h.broker.wait_for(_DEVICE)
    for payload in payloads:
        assert h.broker.inject("homeassistant/status", payload)
    await h.until(lambda: _JITTER in h.clock.sleeps)
    h.clock.advance(_JITTER)
    await h.broker.wait_for(_DEVICE, count=2)
    assert h.clock.sleeps.count(_JITTER) == 1  # offline scheduled nothing; a second online replaced the first


async def _offline_then_online(h: Harness) -> None:
    await _birth(h, b"offline", b"online")


async def _debounced(h: Harness) -> None:
    await _birth(h, b"online", b"online")  # the second cancels the first's pending republish


async def _vanished_zone(h: Harness) -> None:
    await h.broker.wait_for(_DEVICE)
    assert {"zone_3_fault", "zone_3_bypass"} <= _cmps(h.broker.payloads(_DEVICE)[0]).keys()
    h.fake.scenario = dataclasses.replace(h.fake.scenario, zones=h.fake.scenario.zones[:2])
    await h.next_poll(1)
    await h.broker.wait_for(_DEVICE, count=2)
    removed = _cmps(h.broker.payloads(_DEVICE)[1])
    assert (removed["zone_3_fault"], removed["zone_3_bypass"]) == (
        {"p": "binary_sensor"},
        {"p": "switch"},
    )
    await h.next_poll(2)
    await h.broker.wait_for(_DEVICE, count=3)
    assert not {"zone_3_fault", "zone_3_bypass"} & _cmps(h.broker.payloads(_DEVICE)[2]).keys()


def _broker_sleeps(h: Harness) -> list[float]:
    return [delay for delay in h.clock.sleeps if delay not in (POLL, _JITTER)]


async def _vanished_zone_broker_down(h: Harness) -> None:
    await h.broker.wait_for(_DEVICE)
    h.broker.fail_connects(2)
    h.broker.drop()
    await h.until(lambda: len(_broker_sleeps(h)) == 1)
    h.fake.scenario = dataclasses.replace(h.fake.scenario, zones=h.fake.scenario.zones[:2])
    await h.next_poll(1)  # the removal is cached, not sent; the first reconnect is refused
    await h.until(lambda: len(_broker_sleeps(h)) == 2)
    await h.next_poll(2)  # a second poll without zone 3; the second reconnect is refused
    await h.until(lambda: len(_broker_sleeps(h)) == 3)
    await h.waiting(3)
    h.clock.advance(_broker_sleeps(h)[-1])
    await h.broker.wait_for(_DEVICE, count=2)
    removed = _cmps(h.broker.payloads(_DEVICE)[1])
    assert removed["zone_3_fault"] == {"p": "binary_sensor"}  # the removal survived the outage


async def _birth_after_close(h: Harness) -> None:
    await h.broker.wait_for(_DEVICE)
    ha = h.bridge._ha
    assert ha is not None
    await ha.aclose()  # shutdown has begun; the reader runs until the broker task is cancelled
    assert h.broker.inject("homeassistant/status", b"online")
    await h.until(h.broker._inbox.empty)
    await asyncio.sleep(0.01)
    assert _JITTER not in h.clock.sleeps  # no republish was scheduled


async def _birth_without_retain(h: Harness) -> None:
    await h.broker.wait_for(_DEVICE)
    before = len(h.broker.publishes)
    assert h.broker.inject("homeassistant/status", b"online")
    await h.until(lambda: _JITTER in h.clock.sleeps)
    h.clock.advance(_JITTER)
    await h.broker.wait_for(f"{BASE}/availability", b"online", count=2)
    after = [m.topic for m in h.broker.publishes[before:]]
    assert (after[0], after[-1]) == (
        _DEVICE,
        f"{BASE}/availability",
    )  # config, state, then availability
    assert f"{BASE}/area/1" in after


async def _covered_area_gone(h: Harness) -> None:
    state = f"{BASE}/ha/alarm/house/state"
    await h.broker.wait_for(state, b"disarmed")
    areas = (
        dataclasses.replace(DEFAULT_AREAS[0], armed=True),
        DEFAULT_AREAS[1],
    )  # area 3 removed, area 1 armed
    h.fake.scenario = dataclasses.replace(h.fake.scenario, areas=areas)
    await h.next_poll(1)
    await h.waiting(2)
    await h.send_s3(s3_frame(s3_body("Zq", 't "CL', 'u 00001"ADMIN', 'a 002"INTERIOR')))  # area 2 armed
    await h.broker.wait_for(f"{BASE}/area/2", count=2)
    assert h.broker.payloads(state) == [b"disarmed"]  # unknown: nothing derived from area 3's last state


async def _disarmed_after_alarm(h: Harness) -> None:
    state = f"{BASE}/ha/alarm/house/state"
    await h.broker.wait_for(state, b"triggered")
    h.fake.scenario = _THREE_AREAS  # the panel clears the alarm flag on the disarm
    await h.send_s3(s3_frame(s3_body("Zq", 't "OP', 'u 00001"ADMIN', 'a 001"PERIMETER')))
    await h.broker.wait_for(state, b"disarmed")  # from a refresh the event queued, not the next poll


def _scans(h: Harness) -> int:
    return sum(request.startswith(b"@    1?WA01") for request in h.fake.requests)


async def _alarm_event_burst(h: Harness) -> None:
    await h.broker.wait_for(f"{BASE}/ha/alarm/house/state", b"triggered")
    before = _scans(h)
    armed, disarmed = (
        s3_frame(s3_body("Zq", f't "{code}', 'u 00001"ADMIN', 'a 002"INTERIOR')) for code in ("CL", "OP")
    )
    await h.send_s3(*[armed, disarmed] * 4)  # each one changes area 2
    await h.broker.wait_for(f"{BASE}/event", count=8)
    await h.until(lambda: h.bridge._inbox.qsize() == 0 and h.bridge._changes.empty())
    await h.waiting(2)
    assert _scans(h) - before <= 2  # merged: not one full refresh per event


async def _triggered_by_alarm_event(h: Harness) -> None:
    state = f"{BASE}/ha/alarm/house/state"
    await h.broker.wait_for(state, b"armed_home")
    h.fake.scenario = _ALARMED  # the ?WA alarm flag; the Za event itself carries none
    await h.send_s3(s3_frame(s3_body("Za", 't "BU', 'z 001"FRONT', 'a 001"PERIMETER')))
    await h.broker.wait_for(state, b"triggered")  # from a refresh the event queued, not the next poll


async def _state_after_command(h: Harness) -> None:
    state = f"{BASE}/ha/alarm/house/state"
    await h.broker.wait_for(state, b"disarmed")
    h.fake.script("!C01,NNN", "+C")
    h.fake.scenario = _HOME
    assert h.broker.inject(_HOUSE_SET, b"ARM_HOME")
    await h.broker.wait_for(state, b"armed_home")  # from a refresh the command queued, not the next poll


async def _purge(h: Harness) -> None:
    await h.broker.wait_for(_DEVICE)
    await h.bridge.stop()  # pydmp-mqtt --purge-ha-discovery runs with the bridge stopped
    await h.bridge.purge_ha_discovery()
    assert h.broker.publishes[-1] == Published(_DEVICE, b"", 1, retain=True)
    assert h.fake.requests[-1] == b"@    1!V0\r"  # logged out of the panel again


async def _disabled(h: Harness) -> None:
    await h.next_poll(1)
    await h.waiting(2)  # a second refresh has published everything it was going to
    assert h.broker.subscriptions == []
    assert not [m.topic for m in h.broker.publishes if not m.topic.startswith(f"{BASE}/")]


async def _alarm_state(h: Harness) -> None:
    await h.broker.wait_for(f"{BASE}/ha/alarm/house/state", b"disarmed")
    await h.send_s3(
        s3_frame(s3_body("Zq", 't "CL', 'u 00001"ADMIN', 'a 001"PERIMETER'))
    )  # "Realtime events": area 1 armed
    await h.broker.wait_for(f"{BASE}/ha/alarm/house/state", b"armed_home")


@dataclass(frozen=True)
class LifecycleRow:
    """What the test does once the bridge is online, and its HA and command settings."""

    drive: Callable[[Harness], Awaitable[None]]
    ha_discovery: Mapping[str, object] = field(default_factory=lambda: {"enabled": True})
    commands: Mapping[str, object] | None = None
    listener: bool = False
    scenario: Scenario = field(default_factory=Scenario)
    retain: bool = True


@pytest.mark.parametrize(
    "row",
    [
        # HA's birth topic: only "online" schedules a republish, after the jitter delay.
        pytest.param(LifecycleRow(_offline_then_online), id="birth-offline-then-online"),
        pytest.param(LifecycleRow(_debounced), id="birth-debounced"),
        # Off (the default): no subscription and nothing outside the bridge's own topics.
        pytest.param(LifecycleRow(_disabled, {"enabled": False}), id="disabled"),
        # A zone gone from the refresh: removed once as {"p": <platform>}, then omitted.
        pytest.param(LifecycleRow(_vanished_zone, commands=_ON), id="vanished-zone-removed-once"),
        # ...and a removal computed while the broker is down stays pending until a payload carrying it is sent.
        pytest.param(LifecycleRow(_vanished_zone_broker_down), id="vanished-zone-broker-down"),
        # Once closed (shutdown), a birth message schedules nothing that could outlive the bridge.
        pytest.param(LifecycleRow(_birth_after_close), id="birth-after-close"),
        # Without retained messages HA's birth also needs every state and the availability again.
        pytest.param(LifecycleRow(_birth_without_retain, retain=False), id="birth-without-retain"),
        # The empty retained payload deletes the whole device (its identity read with one login).
        pytest.param(LifecycleRow(_purge), id="purge"),
        # The derived alarm-panel state is published after a refresh and after a Serial 3 arming event.
        pytest.param(
            LifecycleRow(_alarm_state, _ha(), _ON, listener=True, scenario=_THREE_AREAS),
            id="alarm-state-on-event",
        ),
        # A covered area missing from the refresh makes the state unknown: nothing is published, after the
        # refresh or after an event.
        pytest.param(
            LifecycleRow(_covered_area_gone, _ha(), _ON, listener=True, scenario=_THREE_AREAS),
            id="alarm-state-area-gone",
        ),
        # An event carries no alarm flag: one arriving while a covered area is in alarm queues a refresh.
        pytest.param(
            LifecycleRow(_disarmed_after_alarm, _ha(), _ON, listener=True, scenario=_ALARMED),
            id="alarm-state-disarmed-after-alarm",
        ),
        # ...and a burst of them queues one refresh, not one each (the Serial 3 port has no authentication).
        pytest.param(
            LifecycleRow(_alarm_event_burst, _ha(), _ON, listener=True, scenario=_ALARMED),
            id="alarm-state-event-burst",
        ),
        # A Za alarm event changes no state itself: it queues a refresh, which reads the ?WA alarm flag.
        pytest.param(
            LifecycleRow(_triggered_by_alarm_event, _ha(), _ON, listener=True, scenario=_HOME),
            id="alarm-state-triggered-by-alarm-event",
        ),
        # A successful command queues a refresh: HA's non-optimistic controls do not wait for the next poll.
        pytest.param(
            LifecycleRow(_state_after_command, _ha(), _ON, scenario=_THREE_AREAS),
            id="alarm-state-after-command",
        ),
    ],
)
async def test_discovery_lifecycle(
    bridge_harness: BridgeHarness, monkeypatch: pytest.MonkeyPatch, row: LifecycleRow
) -> None:
    monkeypatch.setattr(ha_publisher, "_uniform", lambda high: high / 2)
    async with bridge_harness(
        row.scenario,
        listener=row.listener,
        commands=row.commands,
        ha_discovery=row.ha_discovery,
        retain=row.retain,
    ) as h:
        await h.broker.wait_for(f"{BASE}/availability", b"online")
        await row.drive(h)
    if row.drive in (_offline_then_online, _debounced):
        assert h.broker.payloads(_DEVICE)[1] == h.broker.payloads(_DEVICE)[0]
        assert len(h.broker.payloads(_DEVICE)) == 2  # exactly one republish
