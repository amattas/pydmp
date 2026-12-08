"""The payload of every bridge topic (:class:`~pydmp.mqtt.topics.Topics` names them).

Every JSON payload is ``json.dumps(sort_keys=True, separators=(",", ":"))``, so equal states give equal bytes
(the publisher diffs on bytes). States are published as lower-case member names: ``armed``/``disarmed``
(docs/protocol.md "Areas ``?WA<aa>``"), the ``ZoneState`` name (``bypassed`` when the ``?WB`` letter is
``X``, which wins over every other status, "Zones ``?WB``"), the ``OutputState`` name ("Outputs ``?WQ<sss>``")
and ``normal``/``trouble``/``null`` per ``?WS`` item ("System status ``?WS``").
"""

import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import fields
from enum import Enum
from typing import Final, Protocol

from .. import (
    AreaState,
    OutputInfo,
    PanelIdentity,
    PanelSnapshot,
    ParsedEvent,
    SystemStatus,
    ZoneState,
)
from .topics import Topics

ONLINE: Final = b"online"
OFFLINE: Final = b"offline"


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


def snapshot_payloads(
    topics: Topics,
    identity: PanelIdentity,
    snapshot: PanelSnapshot,
    *,
    areas: Iterable[AreaView],
    zones: Iterable[ZoneView],
) -> Iterator[tuple[str, bytes]]:
    """Every retained state topic of one refresh with its payload: identity, system, areas, zones, outputs.

    Args:
        topics: The bridge's topics.
        identity: The panel's identity (read at connect).
        snapshot: The refresh (its system status and outputs).
        areas: The refresh's areas; each is encoded only when its pair is taken.
        zones: The refresh's zones, likewise.

    Yields:
        ``(topic, payload)`` pairs.
    """
    yield topics.identity, encode_identity(identity)
    if snapshot.system is not None:
        yield topics.system, encode_system(snapshot.system)
    for area in areas:
        yield topics.area(area.number), encode_area(area)
    for zone in zones:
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
