"""Home Assistant MQTT discovery: one single-topic device payload over the bridge's state topics.

Every entity reads a state topic the bridge already publishes (``topics.py``), in its lower-case vocabulary,
never a wire letter. An ``alarm_control_panel`` exists only for an area set configured under
``mqtt.ha_discovery.alarm_panels``: the panel reports armed or disarmed per area (docs/protocol.md "Areas
``?WA<aa>``"), so an HA mode is exactly the set of covered areas it arms.
"""

from collections.abc import Mapping
from typing import Literal

from .. import AreaInfo, AreaState
from .ha_config import AlarmPanelConfig, HaArmState

type HaAlarmState = HaArmState | Literal["disarmed", "triggered"]
"""A state published for an HA alarm panel (never ``arming`` or ``pending``: the panel reports neither)."""


def alarm_panel_state(panel: AlarmPanelConfig, areas: Mapping[int, AreaInfo]) -> HaAlarmState | None:
    """The HA state of a configured alarm panel.

    Args:
        panel: The alarm panel.
        areas: The latest ``?WA`` rows by area number.

    Returns:
        ``None`` when a covered area is missing (nothing is published); ``triggered`` when a covered area has
        the alarm flag; ``disarmed`` when no covered area is armed; the mode whose set equals the armed covered
        areas exactly; otherwise the panel's ``fallback_state``.
    """
    covered = [areas.get(number) for number in panel.areas]
    if any(area is None for area in covered):
        return None
    if any(area.in_alarm for area in covered if area is not None):
        return "triggered"
    armed = frozenset(area.number for area in covered if area is not None and area.state is AreaState.ARMED)
    if not armed:
        return "disarmed"
    matches = [mode for mode, mode_areas in panel.modes.items() if mode_areas == armed]
    return matches[0] if len(matches) == 1 else panel.fallback_state
