"""``EntityRegistry``: one live :class:`Area`, :class:`Zone` and :class:`Output` per number, per panel.

Every write builds a new dict and rebinds it (copy-on-write), so a read-only mapping a reader already holds,
on any thread, never changes size while it is iterated.
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import final

from ..model.snapshot import PanelSnapshot
from .area import Area
from .output import Output
from .sender import CommandSender
from .zone import Zone


def _get_or_create[E](entities: dict[int, E], number: int, make: Callable[[int], E]) -> tuple[E, dict[int, E]]:
    """The entity for ``number`` and the dict holding it (a new dict when the entity was created)."""
    if (found := entities.get(number)) is not None:
        return found, entities
    entity = make(number)
    return entity, {**entities, number: entity}


@final
class EntityRegistry:
    """Get-or-create handles and read-only views of them, updated in place from each snapshot."""

    __slots__ = ("_areas", "_outputs", "_sender", "_zones")

    def __init__(self, sender: CommandSender) -> None:
        """Create an empty registry.

        Args:
            sender: The panel the handles send their commands through.
        """
        self._sender = sender
        self._areas: dict[int, Area] = {}
        self._zones: dict[int, Zone] = {}
        self._outputs: dict[int, Output] = {}

    def _area(self, number: int) -> Area:
        return Area(self._sender, number)

    def _zone(self, number: int) -> Zone:
        return Zone(self._sender, number)

    def _output(self, number: int) -> Output:
        return Output(self._sender, number, f"Output {number}")

    def area(self, number: int) -> Area:
        """The area handle for ``number``, created on first use.

        Raises:
            DMPInvalidParameterError: If the number is outside 1-32.
        """
        area, self._areas = _get_or_create(self._areas, number, self._area)
        return area

    def zone(self, number: int) -> Zone:
        """The zone handle for ``number``, created on first use.

        Raises:
            DMPInvalidParameterError: If the number is outside 1-999.
        """
        zone, self._zones = _get_or_create(self._zones, number, self._zone)
        return zone

    def output(self, number: int) -> Output:
        """The output handle for ``number``, created on first use (named ``Output <n>``).

        Raises:
            DMPInvalidParameterError: If the number is outside 1-999.
        """
        output, self._outputs = _get_or_create(self._outputs, number, self._output)
        return output

    @property
    def areas(self) -> Mapping[int, Area]:
        """Every area handle by number (read-only)."""
        return MappingProxyType(self._areas)

    @property
    def zones(self) -> Mapping[int, Zone]:
        """Every zone handle by number (read-only)."""
        return MappingProxyType(self._zones)

    @property
    def outputs(self) -> Mapping[int, Output]:
        """Every output handle by number (read-only)."""
        return MappingProxyType(self._outputs)

    def apply(self, snapshot: PanelSnapshot) -> None:
        """Update (or create) the handle of every area and zone in ``snapshot``, synchronously.

        Handles the snapshot does not name are kept unchanged.

        Args:
            snapshot: A complete refresh.
        """
        areas, zones = dict(self._areas), dict(self._zones)
        for area_info in snapshot.areas:
            if area_info.number not in areas:
                areas[area_info.number] = self._area(area_info.number)
            areas[area_info.number].update_from(area_info)
        for zone_info in snapshot.zones:
            if zone_info.number not in zones:
                zones[zone_info.number] = self._zone(zone_info.number)
            zones[zone_info.number].update_from(zone_info)
        self._areas, self._zones = areas, zones
