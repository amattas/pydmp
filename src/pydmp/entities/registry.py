"""``EntityRegistry``: one live :class:`Area` and :class:`Zone` per number, :class:`Output` per selector.

Every write builds a new dict and rebinds it (copy-on-write), so a read-only mapping a reader already holds,
on any thread, never changes size while it is iterated.
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import final

from ..model.snapshot import PanelSnapshot
from .area import Area
from .output import SELECTOR, Output
from .sender import CommandSender
from .zone import Zone


def _get_or_create[K, E](entities: dict[K, E], key: K, make: Callable[[K], E]) -> tuple[E, dict[K, E]]:
    """The entity for ``key`` and the dict holding it (a new dict when the entity was created)."""
    if (found := entities.get(key)) is not None:
        return found, entities
    entity = make(key)
    return entity, {**entities, key: entity}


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
        self._outputs: dict[str, Output] = {}

    def _area(self, number: int) -> Area:
        return Area(self._sender, number)

    def _zone(self, number: int) -> Zone:
        return Zone(self._sender, number)

    def _output(self, selector: str) -> Output:
        output = Output(self._sender, selector)
        output.name = f"Output {selector if output.number is None else output.number}"
        return output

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

    def output(self, selector: int | str) -> Output:
        """The output handle for ``selector``, created on first use (named ``Output <n>`` until read).

        ``1`` and ``"001"`` name the same handle.

        Raises:
            DMPInvalidParameterError: If the selector is not an output 1-999, ``D01``-``D96`` or ``F01``-``F20``.
        """
        output, self._outputs = _get_or_create(self._outputs, SELECTOR.normalise(selector), self._output)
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
    def outputs(self) -> Mapping[str, Output]:
        """Every output handle by canonical selector (read-only)."""
        return MappingProxyType(self._outputs)

    def apply(self, snapshot: PanelSnapshot) -> None:
        """Update (or create) the handle of every area, zone and output in ``snapshot``, synchronously.

        Handles the snapshot does not name are kept unchanged.

        Args:
            snapshot: A complete refresh.
        """
        areas, zones, outputs = dict(self._areas), dict(self._zones), dict(self._outputs)
        for area_info in snapshot.areas:
            if area_info.number not in areas:
                areas[area_info.number] = self._area(area_info.number)
            areas[area_info.number].update_from(area_info)
        for zone_info in snapshot.zones:
            if zone_info.number not in zones:
                zones[zone_info.number] = self._zone(zone_info.number)
            zones[zone_info.number].update_from(zone_info)
        for output_info in snapshot.outputs:
            if output_info.selector not in outputs:
                outputs[output_info.selector] = self._output(output_info.selector)
            outputs[output_info.selector].update_from(output_info)
        self._areas, self._zones, self._outputs = areas, zones, outputs
