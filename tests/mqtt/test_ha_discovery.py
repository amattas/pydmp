"""Home Assistant MQTT discovery: the alarm-panel state rule, payloads, command routing and lifecycle."""

import pytest

from pydmp import AreaInfo, AreaState
from pydmp.mqtt.ha_config import AlarmPanelConfig
from pydmp.mqtt.ha_discovery import HaAlarmState, alarm_panel_state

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
