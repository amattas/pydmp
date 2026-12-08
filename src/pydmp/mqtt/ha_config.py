"""The ``mqtt.ha_discovery`` config section: Home Assistant MQTT discovery, read into frozen values.

Off by default. An HA ``alarm_control_panel`` exists only for an area set the owner configures under
``alarm_panels`` (no default Home/Sleep/Away mapping): the panel reports armed or disarmed per area only
(docs/protocol.md "Areas ``?WA<aa>``"), so a mode is a set of armed areas. An alarm panel is a command
surface, so it needs ``mqtt.commands.enabled``.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, Literal, TypeGuard, final

from .._config import ConfigError
from ._validate import boolean, check_keys, mapping, text
from .topics import HA_PREFIX, validate_topic_prefix

type HaArmState = Literal["armed_home", "armed_away", "armed_night", "armed_vacation", "armed_custom_bypass"]
"""An armed state of an HA alarm panel, and the name of a configured mode."""

ARM_STATES: Final[tuple[HaArmState, ...]] = (
    "armed_home",
    "armed_away",
    "armed_night",
    "armed_vacation",
    "armed_custom_bypass",
)
MAX_AREA: Final = 32
"""Highest area number (docs/protocol.md "Panel prerequisites and limits": XR550, 32 areas)."""
MAX_JITTER: Final = 60.0
DEFAULT_JITTER: Final = 5.0
_PATH: Final = "mqtt.ha_discovery"
_KEYS: Final = frozenset({"enabled", "prefix", "jitter", "device_name", "zone_device_classes", "alarm_panels"})
_PANEL_KEYS: Final = frozenset({"id", "name", "areas", "modes", "fallback_state", "arm_flags"})
_FLAGS: Final = ("bypass", "force", "instant")
_SLUG: Final = re.compile(r"[a-z0-9_]{1,32}")
_DEVICE_CLASS: Final = re.compile(r"[a-z_]{1,32}")
_MAX_ZONE: Final = 999


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ArmFlags:
    """The ``!C`` flags of every arm command of one alarm panel (docs/protocol.md "Arm ``!C``"), ``NNN`` by default.

    Attributes:
        bypass: Bypass faulted zones.
        force: Force-arm bad zones.
        instant: Arm without entry/exit delay.
    """

    bypass: bool = False
    force: bool = False
    instant: bool = False


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class AlarmPanelConfig:
    """One HA alarm panel over an owner-chosen set of areas.

    Attributes:
        id: Slug naming its topics and component (``[a-z0-9_]{1,32}``).
        name: Its HA name.
        areas: The areas it covers (disarm disarms them all).
        modes: The areas each HA arm mode arms; each a subset of ``areas``.
        fallback_state: Shown when the armed covered areas match no mode exactly.
        arm_flags: The ``!C`` flags of its arm commands.
    """

    id: str
    name: str
    areas: tuple[int, ...]
    modes: Mapping[HaArmState, frozenset[int]]
    fallback_state: HaArmState
    arm_flags: ArmFlags = ArmFlags()


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class HaDiscoveryConfig:
    """Home Assistant MQTT discovery settings.

    Attributes:
        enabled: Publish the discovery payload.
        prefix: HA's discovery prefix; HA's birth topic is ``<prefix>/status``.
        jitter: Most seconds of random delay before a republish on HA's birth message.
        device_name: The HA device name; ``None`` for ``DMP <model>``.
        zone_device_classes: HA ``binary_sensor`` device class by zone number.
        alarm_panels: The configured alarm panels (none by default).
    """

    enabled: bool = False
    prefix: str = HA_PREFIX
    jitter: float = DEFAULT_JITTER
    device_name: str | None = None
    zone_device_classes: Mapping[int, str] = field(default_factory=dict)
    alarm_panels: tuple[AlarmPanelConfig, ...] = ()


def parse_ha_discovery(section: Mapping[object, object], *, commands_enabled: bool) -> HaDiscoveryConfig:
    """Read the ``mqtt.ha_discovery`` section.

    Args:
        section: The section (``{}`` when absent).
        commands_enabled: ``mqtt.commands.enabled``.

    Returns:
        The settings.

    Raises:
        ConfigError: A key is unknown or invalid, or ``alarm_panels`` is given while commands are disabled; the
            message names the key path and the rule.
    """
    check_keys(section, _KEYS, _PATH)
    panels = _alarm_panels(section.get("alarm_panels", []))
    if panels and not commands_enabled:
        raise ConfigError(f"Invalid config: '{_PATH}.alarm_panels' needs 'mqtt.commands.enabled: true'")
    name = section.get("device_name")
    return HaDiscoveryConfig(
        enabled=boolean(section.get("enabled", False), f"{_PATH}.enabled"),
        prefix=_prefix(section.get("prefix", HA_PREFIX)),
        jitter=_jitter(section.get("jitter", DEFAULT_JITTER)),
        device_name=None if name is None else text(name, f"{_PATH}.device_name"),
        zone_device_classes=_device_classes(
            mapping(section.get("zone_device_classes"), f"{_PATH}.zone_device_classes")
        ),
        alarm_panels=panels,
    )


def _is_arm_state(value: object) -> TypeGuard[HaArmState]:
    return value in ARM_STATES


def _invalid(path: str, rule: str) -> ConfigError:
    return ConfigError(f"Invalid config: '{path}' {rule}")


def _prefix(value: object) -> str:
    path = f"{_PATH}.prefix"
    prefix = text(value, path)
    try:
        return validate_topic_prefix(prefix)  # no wildcard, NUL, leading '$' or edge '/'
    except ValueError as exc:
        raise _invalid(path, str(exc)) from None


def _jitter(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= MAX_JITTER:
        raise _invalid(f"{_PATH}.jitter", f"must be a number of seconds 0-{MAX_JITTER:g}")
    return float(value)


def _device_classes(section: Mapping[object, object]) -> Mapping[int, str]:
    path = f"{_PATH}.zone_device_classes"
    classes: dict[int, str] = {}
    for zone, device_class in section.items():
        if isinstance(zone, bool) or not isinstance(zone, int) or not 1 <= zone <= _MAX_ZONE:
            raise _invalid(path, f"keys must be zone numbers 1-{_MAX_ZONE}")
        if not isinstance(device_class, str) or not _DEVICE_CLASS.fullmatch(device_class):
            raise _invalid(f"{path}.{zone}", "must be an HA device class (1-32 of a-z _)")
        classes[zone] = device_class
    return classes


def _alarm_panels(value: object) -> tuple[AlarmPanelConfig, ...]:
    path = f"{_PATH}.alarm_panels"
    if not isinstance(value, list):
        raise _invalid(path, "must be a list")
    panels: list[AlarmPanelConfig] = []
    for index, item in enumerate(value):
        item_path = f"{path}[{index}]"
        panel = _alarm_panel(mapping(item, item_path, required=True), item_path)
        if any(panel.id == other.id for other in panels):
            raise _invalid(f"{item_path}.id", "must be unique")
        panels.append(panel)
    return tuple(panels)


def _missing(path: str) -> ConfigError:
    return ConfigError(f"Invalid config: missing required key '{path}'")


def _required(section: Mapping[object, object], key: str, path: str) -> object:
    if section.get(key) is None:
        raise _missing(f"{path}.{key}")
    return section[key]


def _alarm_panel(section: Mapping[object, object], path: str) -> AlarmPanelConfig:
    check_keys(section, _PANEL_KEYS, path)
    panel_id = _required(section, "id", path)
    if not isinstance(panel_id, str) or not _SLUG.fullmatch(panel_id):
        raise _invalid(f"{path}.id", "must be 1-32 of a-z 0-9 _")
    areas = _areas(_required(section, "areas", path), f"{path}.areas")
    modes = _modes(mapping(section.get("modes"), f"{path}.modes"), frozenset(areas), f"{path}.modes")
    fallback = section.get("fallback_state", None if modes else "armed_custom_bypass")
    if fallback is None:
        raise _missing(f"{path}.fallback_state")
    if not _is_arm_state(fallback):
        raise _invalid(f"{path}.fallback_state", f"must be {_arm_state_list()}")
    return AlarmPanelConfig(
        id=panel_id,
        name=text(_required(section, "name", path), f"{path}.name"),
        areas=areas,
        modes=modes,
        fallback_state=fallback,
        arm_flags=_arm_flags(mapping(section.get("arm_flags"), f"{path}.arm_flags"), f"{path}.arm_flags"),
    )


def _areas(value: object, path: str) -> tuple[int, ...]:
    rule = f"must be unique area numbers 1-{MAX_AREA}"
    if not isinstance(value, list) or not value or not all(type(area) is int for area in value):
        raise _invalid(path, rule)
    if len(set(value)) != len(value) or not all(1 <= area <= MAX_AREA for area in value):
        raise _invalid(path, rule)
    return tuple(value)


def _arm_state_list() -> str:
    names = sorted(ARM_STATES)
    return f"{', '.join(names[:-1])} or {names[-1]}"


def _modes(section: Mapping[object, object], areas: frozenset[int], path: str) -> Mapping[HaArmState, frozenset[int]]:
    modes: dict[HaArmState, frozenset[int]] = {}
    for mode, value in section.items():
        if not _is_arm_state(mode):
            raise _invalid(path, f"keys must be {_arm_state_list()}")
        mode_areas = frozenset(_areas(value, f"{path}.{mode}"))
        if not mode_areas <= areas:
            raise _invalid(f"{path}.{mode}", "must be a subset of its areas")
        if mode_areas in modes.values():  # alarm_panel_state could show neither mode, only the fallback
            raise _invalid(f"{path}.{mode}", "must differ from every other mode's areas")
        modes[mode] = mode_areas
    return modes


def _arm_flags(section: Mapping[object, object], path: str) -> ArmFlags:
    check_keys(section, frozenset(_FLAGS), path)
    bypass, force, instant = (boolean(section.get(flag, False), f"{path}.{flag}") for flag in _FLAGS)
    return ArmFlags(bypass=bypass, force=force, instant=instant)
