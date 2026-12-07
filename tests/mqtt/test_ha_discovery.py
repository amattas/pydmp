"""Home Assistant MQTT discovery: the alarm-panel state rule, payloads, command routing and lifecycle."""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pydmp import AreaInfo, AreaState, DMPPanel, __version__
from pydmp.mqtt.config import MqttConfig, load_bridge_config
from pydmp.mqtt.ha_config import AlarmPanelConfig
from pydmp.mqtt.ha_discovery import HaAlarmState, alarm_panel_state, build_device_config
from pydmp.mqtt.topics import Topics
from pydmp.testing import FakeArea, FakeOutput, FakePanel, FakeZone, Scenario
from pydmp.testing.scenario import DEFAULT_AREAS
from tests.mqtt.conftest import BASE, BridgeHarness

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
        assert [request[6:-1] for request in h.fake.requests[before:]] == list(row.requests)
