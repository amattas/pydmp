"""MQTT topic names of the bridge under one base topic, and the payload of each.

Every JSON payload is ``json.dumps(sort_keys=True, separators=(",", ":"))``, so equal states give equal bytes
(the publisher diffs on bytes). States are published as lower-case member names: ``armed``/``disarmed``
(docs/protocol.md "Areas ``?WA<aa>``"), the ``ZoneState`` name (``bypassed`` when the ``?WB`` letter is
``X``, which wins over every other status, "Zones ``?WB``"), the ``OutputState`` name ("Outputs ``?WQ<sss>``")
and ``normal``/``trouble``/``null`` per ``?WS`` item ("System status ``?WS``").
"""

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, fields
from enum import Enum
from typing import Final, Protocol, final

from .. import (
    AreaState,
    OutputInfo,
    PanelIdentity,
    PanelSnapshot,
    ParsedEvent,
    SystemStatus,
    ZoneState,
)

ONLINE: Final = b"online"
HA_PREFIX: Final = "homeassistant"
"""Home Assistant's default MQTT discovery prefix."""
OFFLINE: Final = b"offline"
_FORBIDDEN: Final = frozenset("+#\x00")
_ZONE_DIGITS: Final = 3


def validate_topic_prefix(prefix: str) -> str:
    """Check that ``prefix`` can head every bridge topic.

    Args:
        prefix: The base topic, e.g. ``"pydmp/00001"``.

    Returns:
        ``prefix`` unchanged.

    Raises:
        ValueError: It is empty, holds a wildcard (``+``, ``#``) or NUL, starts with ``$`` (broker-reserved) or
            starts or ends with ``/``.
    """
    if not prefix or _FORBIDDEN & set(prefix):
        raise ValueError("must be a non-empty topic without '+', '#' or NUL")
    if prefix.startswith("$"):
        raise ValueError("must not start with '$' (reserved by the broker)")
    if prefix.startswith("/") or prefix.endswith("/"):
        raise ValueError("must not start or end with '/'")
    return prefix


@final
@dataclass(frozen=True, slots=True)
class Topics:
    """Every topic of one bridge, under ``base`` (checked by :func:`validate_topic_prefix`).

    Attributes:
        base: The base topic, e.g. ``"pydmp/00001"``.
        ha_prefix: Home Assistant's discovery prefix (checked the same way).
    """

    base: str
    ha_prefix: str = HA_PREFIX

    @property
    def availability(self) -> str:
        """``<base>/availability``: ``online``/``offline``, retained, and the last will."""
        return f"{self.base}/availability"

    @property
    def identity(self) -> str:
        """``<base>/identity``: the panel's identity, retained."""
        return f"{self.base}/identity"

    @property
    def system(self) -> str:
        """``<base>/system``: the ``?WS`` items, retained."""
        return f"{self.base}/system"

    @property
    def event(self) -> str:
        """``<base>/event``: every Serial 3 event, never retained."""
        return f"{self.base}/event"

    def area(self, number: int) -> str:
        """``<base>/area/<number>``, retained."""
        return f"{self.base}/area/{number}"

    def zone(self, number: int) -> str:
        """``<base>/zone/<number>``, retained."""
        return f"{self.base}/zone/{number}"

    def output(self, selector: str) -> str:
        """``<base>/output/<selector>`` (``001``, ``D01``), retained."""
        return f"{self.base}/output/{selector}"

    def command_filter(self) -> str:
        """``<base>/command/+``: the one subscription; ``+`` is one level, so results never come back to it."""
        return f"{self.base}/command/+"

    def command_topic(self, name: str) -> str:
        """``<base>/command/<name>``: where clients publish a command (never retained)."""
        return f"{self.base}/command/{name}"

    def command_name(self, topic: str) -> str | None:
        """The ``<name>`` level of a ``<base>/command/<name>`` topic; ``None`` for any other topic."""
        prefix = self.command_topic("")
        name = topic.removeprefix(prefix)
        return name if topic.startswith(prefix) and name and "/" not in name else None

    def result_topic(self, name: str) -> str:
        """``<base>/command/<name>/result``: one JSON result per command, never retained."""
        return f"{self.command_topic(name)}/result"

    @property
    def ha_birth(self) -> str:
        """``<ha_prefix>/status``: Home Assistant's birth (``online``) and last will (``offline``)."""
        return f"{self.ha_prefix}/status"

    def ha_device_config(self, node_id: str) -> str:
        """``<ha_prefix>/device/<node_id>/config``: the HA discovery payload of the whole device."""
        return f"{self.ha_prefix}/device/{node_id}/config"

    def ha_alarm_state(self, panel_id: str) -> str:
        """``<base>/ha/alarm/<id>/state``: the derived state of a configured HA alarm panel, retained."""
        return f"{self.base}/ha/alarm/{panel_id}/state"

    def ha_alarm_command(self, panel_id: str) -> str:
        """``<base>/ha/alarm/<id>/set``: HA alarm-panel commands (outside the ``<base>/command/+`` filter)."""
        return f"{self.base}/ha/alarm/{panel_id}/set"

    def ha_zone_bypass_command(self, zone: int) -> str:
        """``<base>/ha/zone/<n>/bypass/set``: an HA bypass switch's ``ON``/``OFF`` (one topic, two commands)."""
        return f"{self.base}/ha/zone/{zone}/bypass/set"

    def ha_zone_bypass_filter(self) -> str:
        """``<base>/ha/zone/+/bypass/set``: the one subscription of every HA bypass switch."""
        return f"{self.base}/ha/zone/+/bypass/set"

    def is_ha_command(self, topic: str) -> bool:
        """Whether ``topic`` is under ``<base>/ha/``, the bridge-owned HA command topics."""
        return topic.startswith(f"{self.base}/ha/")

    def ha_bypass_zone(self, topic: str) -> int | None:
        """The ``<n>`` of a ``<base>/ha/zone/<n>/bypass/set`` topic (1-3 digits); ``None`` for any other topic."""
        head, tail = f"{self.base}/ha/zone/", "/bypass/set"
        level = topic.removeprefix(head).removesuffix(tail)
        matched = topic.startswith(head) and topic.endswith(tail) and len(level) <= _ZONE_DIGITS
        return int(level) if matched and level.isascii() and level.isdigit() else None


class AreaView(Protocol):
    """An area as a ``?WA`` row (``AreaInfo``) or a live handle (``Area``) reports it."""

    @property
    def number(self) -> int:
        """Area number."""
        ...

    @property
    def name(self) -> str:
        """Area name."""
        ...

    @property
    def state(self) -> AreaState | None:
        """Armed or disarmed; ``None`` until read."""
        ...

    @property
    def in_alarm(self) -> bool:
        """``?WA`` alarm flag."""
        ...

    @property
    def in_schedule(self) -> bool:
        """``?WA`` schedule flag."""
        ...

    @property
    def late(self) -> bool:
        """``?WA`` late flag."""
        ...


class ZoneView(Protocol):
    """A zone as a ``?WB`` record (``ZoneInfo``) or a live handle (``Zone``) reports it."""

    @property
    def number(self) -> int:
        """Zone number."""
        ...

    @property
    def name(self) -> str:
        """Zone name."""
        ...

    @property
    def state(self) -> ZoneState | None:
        """Zone status; ``None`` until read."""
        ...


def encode_json(value: object) -> bytes:
    """The bridge's one JSON encoding: sorted keys, no spaces, so equal values give equal bytes.

    Args:
        value: A JSON-serialisable value.

    Returns:
        The UTF-8 JSON bytes.
    """
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _name(member: Enum | None) -> str | None:
    return None if member is None else member.name.lower()


def encode_identity(identity: PanelIdentity) -> bytes:
    """``<base>/identity`` payload: ``PanelIdentity.to_dict()``."""
    return encode_json(identity.to_dict())


def encode_system(status: SystemStatus) -> bytes:
    """``<base>/system`` payload: each item ``normal``, ``trouble`` or ``null`` (not used)."""
    return encode_json({item.name: _name(getattr(status, item.name)) for item in fields(status)})


def encode_area(area: AreaView) -> bytes:
    """``<base>/area/<n>`` payload: ``{number, name, state, alarm, late, schedule}``."""
    return encode_json(
        {
            "number": area.number,
            "name": area.name,
            "state": _name(area.state),
            "alarm": area.in_alarm,
            "late": area.late,
            "schedule": area.in_schedule,
        }
    )


def encode_zone(zone: ZoneView) -> bytes:
    """``<base>/zone/<n>`` payload: ``{number, name, state, bypassed}``."""
    return encode_json(
        {
            "number": zone.number,
            "name": zone.name,
            "state": _name(zone.state),
            "bypassed": zone.state is ZoneState.BYPASSED,
        }
    )


def encode_output(output: OutputInfo) -> bytes:
    """``<base>/output/<selector>`` payload: ``{selector, name, state}``."""
    return encode_json({"selector": output.selector, "name": output.name, "state": _name(output.state)})


def snapshot_payloads(topics: Topics, identity: PanelIdentity, snapshot: PanelSnapshot) -> Iterator[tuple[str, bytes]]:
    """Every retained state topic of one refresh with its payload: identity, system, areas, zones, outputs.

    Args:
        topics: The bridge's topics.
        identity: The panel's identity (read at connect).
        snapshot: The refresh.

    Yields:
        ``(topic, payload)`` pairs.
    """
    yield topics.identity, encode_identity(identity)
    if snapshot.system is not None:
        yield topics.system, encode_system(snapshot.system)
    for area in snapshot.areas:
        yield topics.area(area.number), encode_area(area)
    for zone in snapshot.zones:
        yield topics.zone(zone.number), encode_zone(zone)
    for output in snapshot.outputs:
        yield topics.output(output.selector), encode_output(output)


def encode_result(command: str, request_id: str | None, outcome: Mapping[str, object]) -> bytes:
    """``<base>/command/<name>/result`` payload: ``command`` and ``id`` (``null`` when none) plus ``outcome``.

    Args:
        command: The command name.
        request_id: The validated ``id`` of the command payload, or ``None``.
        outcome: ``ok`` and the outcome's fields (never a payload value).

    Returns:
        The JSON bytes.
    """
    return encode_json({**outcome, "command": command, "id": request_id})


def encode_event(event: ParsedEvent) -> bytes:
    """``<base>/event`` payload: the event's category, codes, area, zone, user, age and qualifiers."""
    return encode_json(
        {
            "category": event.category,
            "type_code": event.type_code,
            "area": event.area_number,
            "area_name": event.area_name,
            "zone": event.zone_number,
            "user": event.user,
            "minutes_ago": event.minutes_ago,
            "is_replay": event.is_replay,
            "qualifiers": list(event.qualifiers),
            "system_code": event.system_code,
        }
    )
