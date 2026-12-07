"""``apply_event``: a Serial 3 event to the zone or area state it implies (orchestration; registry writes).

The reference names the events but maps none of them to a ``?WB``/``?WA`` letter, so the table has two
provenances (and the realtime guide's table carries the same split):

- **Reference-derived** (the event means what the letter means; docs/protocol.md "Realtime events" and
  "Zones ``?WB``"): ``Zx`` → ``X`` bypassed, ``Zd`` → ``L`` low battery, ``Zh`` → ``M`` missing; area from
  ``a``: ``Zq`` ``CL`` → ``A`` armed, ``OP`` → ``D`` disarmed, ``LA`` (late to arm) no change.
- **Consumer-derived** (hass-dmp's mapping, not a protocol fact; unverified until a bench capture compares it
  with ``?WB`` **[bench]**): ``Zt``/``Zw`` → ``S``, ``Zr``/``Zy`` → ``N``, ``Zc`` ``DO``/``HO``/``FO`` → ``O``,
  ``Zc`` ``DC`` → ``N``.

Both obey the precedence "Zones ``?WB``" gives the letter: ``X`` bypassed wins over every other letter, so a
bypassed zone leaves ``X`` only on a ``Zy`` reset; ``L`` only replaces ``N`` and ``M`` only replaces ``O`` (a
zone not held yet is not guessed into either, nor created); ``L`` refines ``N`` ("N normal (L low battery)"),
so an event mapped to ``N`` leaves ``L`` for a ``?WB`` refresh to clear. Every other event (``Za`` alarm,
``Zb`` force-arm, ``Zf`` walk-test fail, …) changes nothing.
"""

from typing import TYPE_CHECKING, Final

from ..const.events import DMPEventType
from ..entities.area import Area
from ..entities.registry import EntityRegistry
from ..entities.zone import Zone
from ..exceptions import DMPInvalidParameterError
from ..model.state import AreaState, ZoneState
from .model import ParsedEvent

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

__all__ = ["apply_event"]

_ZONE_STATES: Final[dict[DMPEventType, ZoneState]] = {
    DMPEventType.ZONE_BYPASS: ZoneState.BYPASSED,  # reference
    DMPEventType.WIRELESS_LOW_BATTERY: ZoneState.LOW_BATTERY,  # reference
    DMPEventType.WIRELESS_ZONE_MISSING: ZoneState.MISSING,  # reference
    DMPEventType.ZONE_TROUBLE: ZoneState.SHORT,  # hass-dmp
    DMPEventType.ZONE_FAULT: ZoneState.SHORT,  # hass-dmp
    DMPEventType.ZONE_RESTORE: ZoneState.NORMAL,  # hass-dmp
    DMPEventType.ZONE_RESET: ZoneState.NORMAL,  # hass-dmp
}
_REALTIME_STATES: Final[dict[str, ZoneState]] = {  # Zc, hass-dmp
    "DO": ZoneState.OPEN,
    "HO": ZoneState.OPEN,
    "FO": ZoneState.OPEN,
    "DC": ZoneState.NORMAL,
}
_ARMING_STATES: Final[dict[str, AreaState]] = {"CL": AreaState.ARMED, "OP": AreaState.DISARMED}  # Zq, reference


def _state(event: ParsedEvent) -> ZoneState | AreaState | None:
    """The state the event implies, or ``None``."""
    code = event.type_code or ""
    if event.category is DMPEventType.ARMING_STATUS:
        return _ARMING_STATES.get(code)
    if event.category is DMPEventType.REAL_TIME_STATUS:
        return _REALTIME_STATES.get(code)
    return _ZONE_STATES.get(event.category) if event.category is not None else None


def _allowed(before: ZoneState | AreaState | None, state: ZoneState | AreaState, event: ParsedEvent) -> bool:
    """Whether ``state`` may replace ``before`` under the ``?WB`` letter precedence."""
    if before is ZoneState.BYPASSED:
        return state is ZoneState.BYPASSED or event.category is DMPEventType.ZONE_RESET
    if before is ZoneState.LOW_BATTERY and state is ZoneState.NORMAL:
        return False
    if state is ZoneState.LOW_BATTERY:
        return before in {ZoneState.NORMAL, ZoneState.LOW_BATTERY}
    if state is ZoneState.MISSING:
        return before in {ZoneState.OPEN, ZoneState.MISSING}
    return True


def _entity(registry: EntityRegistry, event: ParsedEvent, *, create: bool) -> Zone | Area | None:
    """The area (``Zq``) or zone the event names, created when ``create``; ``None`` when there is none."""
    held: Mapping[int, Zone | Area] = registry.zones
    make: Callable[[int], Zone | Area] = registry.zone
    number = event.zone_number
    if event.category is DMPEventType.ARMING_STATUS:
        held, make, number = registry.areas, registry.area, event.area_number
    if number is None:
        return None
    if not create:
        return held.get(number)
    try:
        return make(number)
    except DMPInvalidParameterError:  # a number outside the entity's range (zone 000) names no entity
        return None


def apply_event(registry: EntityRegistry, event: ParsedEvent, *, include_replays: bool = False) -> bool:
    """Update the zone or area an event names to the state it implies, and take the event's name.

    The ``?WB`` letter precedence holds (module docstring): an event it refuses changes nothing and creates no
    entity.

    No account filtering is done here: Serial 3 frames are not authenticated (CRC-16/ARC is computable by
    anyone), so a caller subscribed to a listener shared by several panels must first check
    ``account_matches(event.account, panel_account)``. ``DMPPanel.attach_status_server`` does.

    Args:
        registry: The entities to update (created on first use); call on the loop that owns them.
        event: The event.
        include_replays: Also apply events the panel re-sent late (``is_replay``); they may be older than the
            state already held, so they are skipped by default.

    Returns:
        Whether an entity's state changed.
    """
    if event.is_replay and not include_replays:
        return False
    state = _state(event)
    if state is None:
        return False
    held = _entity(registry, event, create=False)
    before = None if held is None else held.state
    if not _allowed(before, state, event):
        return False
    entity = held if held is not None else _entity(registry, event, create=True)
    if entity is None:
        return False
    name = event.area_name if isinstance(entity, Area) else event.zone_name
    entity.update_state(state, name)
    return entity.state != before
