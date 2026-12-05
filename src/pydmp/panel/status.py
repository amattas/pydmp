"""Status scans: areas and zones (``?WB``), outputs (``?WQ``) and the entity lookups built on them."""

import logging
from typing import Final, cast

from ..entities import Area, CommandSender, Output, Zone
from ..wire import registry
from ..wire.fields import AREA_MAX
from ..wire.pages._legacy import AreaStatus, ZoneStatus, parse_outputs, parse_status
from ..wire.spec import CursorGroup
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

_SCAN_CONTINUATIONS: Final = 10
_END_PAGE: Final = "-"  # the payload of *WB-
_OUTPUT_MAX: Final = 999
_ZONE_MAX: Final = 999
_DEFAULT_OUTPUTS: Final = range(1, 5)
# ?WQ letter -> the Output state 1.x reports (Outputs ?WQ<sss>).
_OUTPUT_STATE: Final = {
    "O": "OF",
    "P": "PL",
    "S": "ON",
    "T": "TP",
    "W": "MO",
    "A": "MO",
    "a": "MO",
    "t": "MO",
}


class StatusMixin(_PanelCore):
    """Area, zone and output status."""

    @property
    def _sender(self) -> CommandSender:
        """This panel as its handles see it (``DMPPanel`` adds the commands from ``ControlMixin``)."""
        return cast("CommandSender", self)

    async def update_status(self) -> None:
        """Update status of all areas and zones from panel (``?WB**Y001`` then up to 10 bare ``?WB``).

        The scan stops at the end page ``*WB-``, the only end-of-list signal (docs/protocol.md "Zones ?WB").
        A row whose number is not ASCII digits in range (areas 1-32, zones 1-999) is skipped.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses a page (``--`` or a ``-`` token).
            DMPInvalidResponseError: If a reply cannot be decoded or answers another command.
        """
        session = self._require_session()
        _LOGGER.debug("Updating panel status")
        requests = [registry.ZONE_SCAN_START.build(start=1)] + [registry.ZONE_SCAN_NEXT.build()] * _SCAN_CONTINUATIONS
        areas: dict[str, AreaStatus] = {}
        zones: dict[str, ZoneStatus] = {}
        async with session.cursor(CursorGroup.STATUS):
            for request in requests:
                payload = (await session.expect_data(request)).payload
                if payload == _END_PAGE:
                    break
                page = parse_status(payload)
                areas.update(page.areas)
                zones.update(page.zones)
        for area in areas.values():
            if (number := _row_number(area.number, AREA_MAX, "area")) is None:
                continue
            if number in self._areas:
                self._areas[number].update_state(area.state, area.name)
            else:
                self._areas[number] = Area(self._sender, number, area.name, area.state)
        for zone in zones.values():
            if (number := _row_number(zone.number, _ZONE_MAX, "zone")) is None:
                continue
            if number in self._zones:
                self._zones[number].update_state(zone.state, zone.name)
            else:
                self._zones[number] = Zone(self._sender, number, zone.name, state=zone.state)
        _LOGGER.info("Status updated: %d areas, %d zones", len(self._areas), len(self._zones))

    async def get_areas(self) -> list[Area]:
        """Get all areas (scanning the panel first if none is known).

        Returns:
            List of Area objects

        Raises:
            DMPConnectionError: If not connected
        """
        self._require_session()
        if not self._areas:
            await self.update_status()
        return sorted(self._areas.values(), key=lambda a: a.number)

    async def get_area(self, number: int) -> Area:
        """Get specific area by number.

        Args:
            number: Area number (1-32)

        Returns:
            Area object

        Raises:
            DMPConnectionError: If not connected
            KeyError: If area not found
        """
        self._require_session()
        if not self._areas:
            await self.update_status()
        if number not in self._areas:
            raise KeyError(f"Area {number} not found")
        return self._areas[number]

    async def get_zones(self) -> list[Zone]:
        """Get all zones (scanning the panel first if none is known).

        Returns:
            List of Zone objects

        Raises:
            DMPConnectionError: If not connected
        """
        self._require_session()
        if not self._zones:
            await self.update_status()
        return sorted(self._zones.values(), key=lambda z: z.number)

    async def get_zone(self, number: int) -> Zone:
        """Get specific zone by number.

        Args:
            number: Zone number (1-999)

        Returns:
            Zone object

        Raises:
            DMPConnectionError: If not connected
            KeyError: If zone not found
        """
        self._require_session()
        if not self._zones:
            await self.update_status()
        if number not in self._zones:
            raise KeyError(f"Zone {number} not found")
        return self._zones[number]

    async def get_outputs(self) -> list[Output]:
        """Get all known outputs; outputs 1-4 are created on demand.

        Prefer calling update_output_status() first to populate real states from the panel.

        Returns:
            List of Output objects
        """
        for number in _DEFAULT_OUTPUTS:
            if number not in self._outputs:
                self._outputs[number] = Output(self._sender, number, f"Output {number}")
        return sorted(self._outputs.values(), key=lambda o: o.number)

    async def get_output(self, number: int) -> Output:
        """Get specific output by number (created on demand).

        Args:
            number: Output number (1-999)

        Returns:
            Output object

        Raises:
            KeyError: If output number invalid
        """
        if not 1 <= number <= _OUTPUT_MAX:
            raise KeyError(f"Output number must be 1-999, got {number}")
        if number not in self._outputs:
            self._outputs[number] = Output(self._sender, number, f"Output {number}")
        return self._outputs[number]

    async def update_output_status(self) -> None:
        """Fetch output status from panel (``?WQ001``, up to 11 rows) and update known outputs.

        Paging by re-sending ``?WQ<last selector>`` is **[bench]** (docs/protocol.md open item 4) and
        arrives later. A row whose selector is not ASCII digits in 1-999 is skipped.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses the query.
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command.
        """
        reply = await self._require_session().expect_data(registry.OUTPUT_STATUS.build(output=1))
        for selector, out in parse_outputs(reply.payload).outputs.items():
            if (number := _row_number(selector, _OUTPUT_MAX, "output")) is None:
                continue
            if number not in self._outputs:
                self._outputs[number] = Output(self._sender, number, out.name)
            self._outputs[number].update_state(_OUTPUT_STATE.get(out.mode, ""), out.name or None)


def _row_number(text: str, high: int, kind: str) -> int | None:
    """The 1..``high`` number of a panel row, or ``None`` (logged, never the row) for a malformed one."""
    digits = text.strip()
    if digits.isascii() and digits.isdigit() and 1 <= int(digits) <= high:
        return int(digits)
    _LOGGER.debug("Skipping a %s row with a malformed number", kind)
    return None
