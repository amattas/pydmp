"""Status scans: areas and zones (``?WB``), outputs (``?WQ``) and the entity lookups built on them."""

import logging
from collections.abc import AsyncIterator, Callable
from typing import Final, cast

from ..entities import Area, CommandSender, Output, Zone
from ..model.snapshot import PanelSnapshot
from ..session.paging import iter_cursor_pages
from ..wire import registry
from ..wire.pages._legacy import AreaStatus, StatusResponse, ZoneStatus, parse_outputs, parse_status
from ..wire.pages.scans import ScanPage, decode_wb_page
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

type _Decode[T] = Callable[[str], ScanPage[T]]

_SCAN_PAGES: Final = 200
"""Page bound of one ``?WB`` scan (pages hold at most 11 records)."""
_OUTPUT_MAX: Final = 999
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


async def _collect[T](pages: AsyncIterator[ScanPage[T]], root: str) -> tuple[T, ...]:
    """Every record of a scan; one count-only WARNING when malformed records were skipped."""
    records: list[T] = []
    skipped = 0
    async for page in pages:
        records.extend(page.records)
        skipped += page.skipped
    if skipped:
        _LOGGER.warning("%s scan skipped %d malformed records", root, skipped)
    return tuple(records)


def _legacy_page(payload: str) -> ScanPage[StatusResponse]:
    return ScanPage((parse_status(payload),), end=payload == "-")


class StatusMixin(_PanelCore):
    """Area, zone and output status."""

    @property
    def _sender(self) -> CommandSender:
        """This panel as its handles see it (``DMPPanel`` adds the commands from ``ControlMixin``)."""
        return cast("CommandSender", self)

    def _zone_pages[T](self, decode: _Decode[T]) -> AsyncIterator[ScanPage[T]]:
        seed, cont = registry.ZONE_SCAN_START.build(start=1), registry.ZONE_SCAN_NEXT.build()
        return iter_cursor_pages(self._require_session(), seed, cont, max_pages=_SCAN_PAGES, decode=decode)

    async def refresh(self) -> PanelSnapshot:
        """Read every zone from the panel (``?WB**Y001``, then bare ``?WB`` until the empty page ``*WB-``).

        Never call it inside ``session.cursor()``: the scan holds the status cursor itself.

        Returns:
            The snapshot.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPSessionExpiredError: If the panel answers ``+V``.
            DMPInvalidResponseError: If a reply cannot be decoded, answers another command, or the ``?WB``
                scan does not end within 200 pages.
        """
        zones = await _collect(self._zone_pages(decode_wb_page), "?WB")
        snapshot = PanelSnapshot(zones=zones)
        self._last_snapshot = snapshot
        _LOGGER.debug("Refreshed: %d areas, %d zones", len(snapshot.areas), len(snapshot.zones))
        return snapshot

    async def update_status(self) -> None:
        """Update status of all areas and zones from panel (``?WB**Y001``, then bare ``?WB`` until ``*WB-``).

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses a page (``--`` or a ``-`` token).
            DMPInvalidResponseError: If a reply cannot be decoded or answers another command.
        """
        _LOGGER.debug("Updating panel status")
        areas: dict[str, AreaStatus] = {}
        zones: dict[str, ZoneStatus] = {}
        for page in await _collect(self._zone_pages(_legacy_page), "?WB"):
            areas.update(page.areas)
            zones.update(page.zones)
        for area in areas.values():
            number = int(area.number)
            if number in self._areas:
                self._areas[number].update_state(area.state, area.name)
            else:
                self._areas[number] = Area(self._sender, number, area.name, area.state)
        for zone in zones.values():
            number = int(zone.number)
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

        Paging past the first page arrives with the ``?WQ`` resend loop.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses the query.
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command.
        """
        reply = await self._require_session().expect_data(registry.OUTPUT_STATUS.build(output=1))
        for selector, out in parse_outputs(reply.payload).outputs.items():
            if not selector.isdigit():
                continue
            number = int(selector)
            if number not in self._outputs:
                self._outputs[number] = Output(self._sender, number, out.name)
            self._outputs[number].update_state(_OUTPUT_STATE.get(out.mode, ""), out.name or None)
