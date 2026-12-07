"""Home Assistant MQTT discovery: one single-topic device payload over the bridge's state topics.

Every entity reads a state topic the bridge already publishes (``topics.py``), in its lower-case vocabulary,
never a wire letter. An ``alarm_control_panel`` exists only for an area set configured under
``mqtt.ha_discovery.alarm_panels``: the panel reports armed or disarmed per area (docs/protocol.md "Areas
``?WA<aa>``"), so an HA mode is exactly the set of covered areas it arms. Command-bearing components (switches,
buttons, alarm panels) appear only with ``mqtt.commands.enabled``, and only for normal-tier commands: nothing
hazardous is ever advertised, and no ``code`` is ever placed in a (retained) discovery payload.
"""

from collections.abc import Iterator, Mapping
from dataclasses import fields
from itertools import chain
from typing import Final, Literal

from .. import (
    AreaState,
    OutputState,
    PanelIdentity,
    PanelSnapshot,
    SystemItemState,
    SystemStatus,
    ZoneState,
    __version__,
)
from .commands import CommandName
from .ha_config import ARM_STATES, AlarmPanelConfig, HaArmState, HaDiscoveryConfig
from .payloads import OFFLINE, ONLINE, AreaView, encode_json
from .topics import Topics

type HaAlarmState = HaArmState | Literal["disarmed", "triggered"]
"""A state published for an HA alarm panel (never ``arming`` or ``pending``: the panel reports neither)."""
type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None
type JsonObject = dict[str, JsonValue]
type _Components = Iterator[tuple[str, JsonObject]]
type HaCommand = tuple[CommandName, Mapping[str, object]]
"""A command name and its payload fields (without ``id``), for :meth:`CommandDispatcher.submit`."""

SUPPORT_URL: Final = "https://amattas.github.io/pydmp/"


def _names(*members: ZoneState) -> list[str]:
    return sorted(member.name.lower() for member in members)


def _on_if(condition: str) -> str:
    return f"{{{{ 'ON' if {condition} else 'OFF' }}}}"


# "Areas ?WA<aa>": Y/B armed, N disarmed (published as armed/disarmed); flags f2 alarm, f4 late.
_ARMED: Final = _on_if(f"value_json.state == '{AreaState.ARMED.name.lower()}'")
# "Zones ?WB": open/short/missing faulted, normal/low battery not; X (bypassed) hides the electrical state and
# '-' (unused) has none, so both read unknown ('None'), never closed.
_FAULTED: Final = _names(ZoneState.OPEN, ZoneState.SHORT, ZoneState.MISSING)
_CLEAR: Final = _names(ZoneState.NORMAL, ZoneState.LOW_BATTERY)
_ZONE_FAULT: Final = (
    f"{{{{ 'ON' if value_json.state in {_FAULTED} else 'OFF' if value_json.state in {_CLEAR} else 'None' }}}}"
)
_BYPASSED: Final = _on_if("value_json.bypassed")
# "Outputs ?WQ<sss>": O off; every other letter is an active output.
_OFF: Final = OutputState.OFF.name.lower()
_STEADY: Final = OutputState.STEADY.name.lower()
_OUTPUT_ON: Final = f"{{{{ 'OFF' if value_json.state == '{_OFF}' else 'ON' }}}}"
_SYSTEM_NAMES: Final[Mapping[str, str]] = {
    "telephone_line_1": "Telephone line 1",
    "ac_power": "AC power",
    "battery": "Battery",
    "tamper": "Tamper",
    "printer": "Printer",
    "wireless": "Wireless",
    "telephone_line_2": "Telephone line 2",
}
_BUTTONS: Final = ((CommandName.SENSOR_RESET, "Sensor reset"), (CommandName.SILENCE_ALARM, "Silence alarm"))
"""The only HA buttons, both normal tier ("Sensor reset ``!E001``"; "Outputs ``!Q``" alarm silence)."""
_DISARM: Final = b"DISARM"
_ARM_PAYLOADS: Final[Mapping[bytes, HaArmState]] = {
    f"ARM_{mode.removeprefix('armed_').upper()}".encode(): mode for mode in ARM_STATES
}
"""HA's default alarm-panel payloads (``ARM_HOME`` ... ``ARM_CUSTOM_BYPASS``) by the mode each arms."""
_SWITCH: Final[Mapping[bytes, CommandName]] = {b"ON": CommandName.ZONE_BYPASS, b"OFF": CommandName.ZONE_RESTORE}


def node_id(identity: PanelIdentity) -> str:
    """The HA device id and ``unique_id`` stem: ``pydmp_<mac>`` (``?ZX1``, 12 lowercase hex digits).

    Args:
        identity: The panel's identity.

    Returns:
        The node id.
    """
    return f"pydmp_{identity.mac}"


def alarm_panel_state(panel: AlarmPanelConfig, areas: Mapping[int, AreaView]) -> HaAlarmState | None:
    """The HA state of a configured alarm panel.

    Args:
        panel: The alarm panel.
        areas: The latest areas by number (``?WA`` rows; after an event, the live handles of the last
            refresh's areas).

    Returns:
        ``None`` when a covered area is missing or unread (nothing is published); ``triggered`` when a covered
        area has the alarm flag; ``disarmed`` when no covered area is armed; the mode whose set equals the armed
        covered areas exactly; otherwise the panel's ``fallback_state``.
    """
    covered = [areas.get(number) for number in panel.areas]
    known = [area for area in covered if area is not None and area.state is not None]
    if len(known) != len(covered):
        return None
    if any(area.in_alarm for area in known):
        return "triggered"
    armed = frozenset(area.number for area in known if area.state is AreaState.ARMED)
    if not armed:
        return "disarmed"
    matches = [mode for mode, mode_areas in panel.modes.items() if mode_areas == armed]
    return matches[0] if len(matches) == 1 else panel.fallback_state


def alarm_command(panel: AlarmPanelConfig, payload: bytes) -> HaCommand | None:
    """The command an HA alarm-panel payload asks for: a PR 21 command name and its payload fields.

    The raw bytes are compared with HA's default payloads (no decoding, so an oversize or non-ASCII payload
    simply matches nothing).

    Args:
        panel: The alarm panel the command topic belongs to.
        payload: The message payload.

    Returns:
        ``arm`` with the configured mode's areas and the panel's flags ("Arm ``!C``"), ``disarm`` with every
        covered area ("Disarm ``!O``"), or ``None`` for an unconfigured mode, ``TRIGGER`` or anything else.
    """
    if payload == _DISARM:
        return CommandName.DISARM, {"areas": sorted(panel.areas)}
    mode = _ARM_PAYLOADS.get(payload)
    areas = None if mode is None else panel.modes.get(mode)
    if areas is None:
        return None
    flags = panel.arm_flags
    return CommandName.ARM, {
        "areas": sorted(areas),
        "bypass": flags.bypass,
        "force": flags.force,
        "instant": flags.instant,
    }


def bypass_command(zone: int, payload: bytes) -> HaCommand | None:
    """The command an HA bypass switch's payload asks for ("Zone bypass / reset ``!X`` ``!Y``").

    Args:
        zone: The zone of the switch's topic.
        payload: The message payload.

    Returns:
        ``zone_bypass`` for ``ON``, ``zone_restore`` for ``OFF``, ``None`` for anything else.
    """
    name = _SWITCH.get(payload)
    return None if name is None else (name, {"zone": zone})


def build_device_config(
    identity: PanelIdentity,
    snapshot: PanelSnapshot,
    cfg: HaDiscoveryConfig,
    topics: Topics,
    *,
    qos: int,
    commands_enabled: bool,
) -> JsonObject:
    """The HA single-topic device discovery payload (``dev``, ``o``, availability and every component).

    Args:
        identity: The panel's identity (``?ZX1`` MAC keys every ``unique_id``).
        snapshot: The latest refresh: one entity set per area, zone, numeric output and used ``?WS`` item.
        cfg: The ``mqtt.ha_discovery`` settings.
        topics: The bridge's topics.
        qos: QoS of every entity's subscriptions.
        commands_enabled: ``mqtt.commands.enabled``; without it every entity is read-only.

    Returns:
        The payload, to be JSON-encoded to ``topics.ha_device_config(node_id(identity))``.
    """
    components = device_components(identity, snapshot, cfg, topics, commands_enabled=commands_enabled)
    return device_payload(identity, cfg, topics, qos=qos, components=components)


def device_components(
    identity: PanelIdentity,
    snapshot: PanelSnapshot,
    cfg: HaDiscoveryConfig,
    topics: Topics,
    *,
    commands_enabled: bool,
) -> dict[str, JsonObject]:
    """Every component of the device payload by component id, each with its ``unique_id``.

    Args:
        identity: The panel's identity.
        snapshot: The latest refresh.
        cfg: The ``mqtt.ha_discovery`` settings.
        topics: The bridge's topics.
        commands_enabled: ``mqtt.commands.enabled``.

    Returns:
        The components (each has ``p``, its platform).
    """
    node = node_id(identity)
    families = chain(
        _areas(snapshot, topics),
        _zones(snapshot, cfg, topics, commands=commands_enabled),
        _outputs(snapshot, topics, commands=commands_enabled),
        _system(snapshot.system, topics),
        _buttons(topics) if commands_enabled else (),
        _alarm_panels(cfg, topics) if commands_enabled else (),
    )
    return {cid: {**component, "unique_id": f"{node}_{cid}"} for cid, component in families}


def device_payload(
    identity: PanelIdentity,
    cfg: HaDiscoveryConfig,
    topics: Topics,
    *,
    qos: int,
    components: Mapping[str, JsonObject],
) -> JsonObject:
    """The device payload around ``components``.

    Args:
        identity: The panel's identity.
        cfg: The ``mqtt.ha_discovery`` settings.
        topics: The bridge's topics.
        qos: QoS of every entity's subscriptions.
        components: The components by id (a removed one is ``{"p": <platform>}``).

    Returns:
        The payload.
    """
    available: JsonObject = {
        "topic": topics.availability,
        "payload_available": ONLINE.decode(),
        "payload_not_available": OFFLINE.decode(),
    }
    return {
        "dev": _device(identity, cfg),
        "o": {"name": "pydmp", "sw_version": __version__, "support_url": SUPPORT_URL},
        "availability": [available],
        "qos": qos,
        "cmps": dict(components),
    }


def _device(identity: PanelIdentity, cfg: HaDiscoveryConfig) -> JsonObject:
    return {
        "identifiers": [node_id(identity)],
        "name": cfg.device_name or f"DMP {identity.model}",
        "manufacturer": "DMP",
        "model": identity.model,
        "sw_version": str(identity.firmware_level),
        "serial_number": identity.serial,
    }


def _entity(platform: str, name: str, state_topic: str, template: str) -> JsonObject:
    return {"p": platform, "name": name, "state_topic": state_topic, "value_template": template}


def _areas(snapshot: PanelSnapshot, topics: Topics) -> _Components:
    for area in snapshot.areas:
        name, topic = area.name or f"Area {area.number}", topics.area(area.number)
        yield f"area_{area.number}_armed", _entity("binary_sensor", f"{name} armed", topic, _ARMED)
        yield f"area_{area.number}_alarm", _entity("binary_sensor", f"{name} alarm", topic, _on_if("value_json.alarm"))
        yield f"area_{area.number}_late", _entity("binary_sensor", f"{name} late", topic, _on_if("value_json.late"))


def _zones(snapshot: PanelSnapshot, cfg: HaDiscoveryConfig, topics: Topics, *, commands: bool) -> _Components:
    for zone in snapshot.zones:
        name, topic = zone.name or f"Zone {zone.number}", topics.zone(zone.number)
        fault = _entity("binary_sensor", name, topic, _ZONE_FAULT)
        if (device_class := cfg.zone_device_classes.get(zone.number)) is not None:
            fault["device_class"] = device_class
        yield f"zone_{zone.number}_fault", fault
        bypass = _entity("switch" if commands else "binary_sensor", f"{name} bypass", topic, _BYPASSED)
        if commands:  # "Zone bypass / reset !X !Y": ON -> zone_bypass, OFF -> zone_restore (bridge-owned topic)
            bypass["command_topic"] = topics.ha_zone_bypass_command(zone.number)
        yield f"zone_{zone.number}_bypass", bypass


def _command_text(**fields: str) -> str:
    return encode_json(fields).decode()


def _outputs(snapshot: PanelSnapshot, topics: Topics, *, commands: bool) -> _Components:
    for output in snapshot.outputs:
        if not output.selector.isdigit():  # doors (Dnn) and favorites have no component
            continue
        cid, name = f"output_{output.selector}", output.name or f"Output {output.selector}"
        component = _entity("switch" if commands else "binary_sensor", name, topics.output(output.selector), _OUTPUT_ON)
        if commands:  # "Outputs !Q": one output_set topic; ON steady, OFF off (state_on/off: the template's)
            component |= {
                "command_topic": topics.command_topic(CommandName.OUTPUT_SET),
                "payload_on": _command_text(id=f"ha:{cid}", output=output.selector, mode=_STEADY),
                "payload_off": _command_text(id=f"ha:{cid}", output=output.selector, mode=_OFF),
                "state_on": "ON",
                "state_off": "OFF",
            }
        yield cid, component


def _system(status: SystemStatus | None, topics: Topics) -> _Components:
    if status is None:
        return
    trouble = SystemItemState.TROUBLE.name.lower()
    for item in fields(status):
        if getattr(status, item.name) is None:  # '-': the panel does not use the item
            continue
        component = _entity(
            "binary_sensor",
            _SYSTEM_NAMES[item.name],
            topics.system,
            _on_if(f"value_json.{item.name} == '{trouble}'"),
        )
        yield f"system_{item.name}", component | {"device_class": "problem", "entity_category": "diagnostic"}


def _buttons(topics: Topics) -> _Components:
    for command, name in _BUTTONS:
        yield (
            command.value,
            {
                "p": "button",
                "name": name,
                "command_topic": topics.command_topic(command),
                "payload_press": _command_text(id=f"ha:{command.value}"),
            },
        )


def _alarm_panels(cfg: HaDiscoveryConfig, topics: Topics) -> _Components:
    for panel in cfg.alarm_panels:
        features: list[JsonValue] = [f"arm_{mode.removeprefix('armed_')}" for mode in ARM_STATES if mode in panel.modes]
        yield (
            f"alarm_{panel.id}",
            {
                "p": "alarm_control_panel",
                "name": panel.name,
                "state_topic": topics.ha_alarm_state(panel.id),
                "command_topic": topics.ha_alarm_command(panel.id),
                "code_arm_required": False,
                "code_disarm_required": False,
                "supported_features": features,
            },
        )
