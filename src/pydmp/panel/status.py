"""Status scans: areas (``?WA``), zones (``?WB``), outputs (``?WQ``) and the entity lookups built on them."""

import logging
from collections.abc import AsyncIterator
from typing import Final, cast

from ..entities import Area, CommandSender, Output, Zone
from ..model.snapshot import AreaInfo, PanelSnapshot
from ..session.paging import ResendWalk, iter_cursor_pages, iter_resend_last
from ..wire import registry
from ..wire.fields import AREA_MAX
from ..wire.pages._legacy import parse_outputs
from ..wire.pages.scans import ScanPage, decode_wa_page, decode_wb_page
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

_ZONE_PAGES: Final = 200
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


def _area_number(area: AreaInfo) -> int:
    return area.number


def _next_area(last: int) -> int | None:
    """``?WA<last+1>``; ``None`` past the last area, so ``?WA33`` is never built."""
    return last + 1 if last < AREA_MAX else None


_AREA_WALK: Final = ResendWalk(key=_area_number, step=_next_area, decode=decode_wa_page, max_pages=AREA_MAX + 1)
"""Areas ``?WA<aa>``: every page that continues the walk adds an area, so 32 areas end it in 33 pages."""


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


class StatusMixin(_PanelCore):
    """Area, zone and output status."""

    @property
    def _sender(self) -> CommandSender:
        """This panel as its handles see it (``DMPPanel`` adds the commands from ``ControlMixin``)."""
        return cast("CommandSender", self)

    async def refresh(self) -> PanelSnapshot:
        """Read every area and zone from the panel.

        Areas come from ``?WA01``, then ``?WA<last+1>`` until ``*WA--``; zones from ``?WB**Y001``, then bare
        ``?WB`` until the empty page ``*WB-``. The two scans run one after the other, each holding the status
        cursor, so never call this inside ``session.cursor()``.

        Returns:
            The snapshot.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPSessionExpiredError: If the panel answers ``+V``.
            DMPInvalidResponseError: If a reply cannot be decoded, answers another command, or the ``?WB``
                scan does not end within 200 pages.
        """
        session = self._require_session()
        areas = await _collect(iter_resend_last(session, registry.AREA_STATUS, 1, _AREA_WALK), "?WA")
        seed, cont = registry.ZONE_SCAN_START.build(start=1), registry.ZONE_SCAN_NEXT.build()
        zone_pages = iter_cursor_pages(session, seed, cont, max_pages=_ZONE_PAGES, decode=decode_wb_page)
        snapshot = PanelSnapshot(areas=areas, zones=await _collect(zone_pages, "?WB"))
        self._last_snapshot = snapshot
        _LOGGER.debug("Refreshed: %d areas, %d zones", len(snapshot.areas), len(snapshot.zones))
        return snapshot

    async def update_status(self) -> None:
        """Update status of all areas and zones from panel (one :meth:`refresh`).

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses a page (``--`` or a ``-`` token).
            DMPInvalidResponseError: If a reply cannot be decoded or answers another command.
        """
        snapshot = await self.refresh()
        for area in snapshot.areas:
            if area.number in self._areas:
                self._areas[area.number].update_state(area.state, area.name)
            else:
                self._areas[area.number] = Area(self._sender, area.number, area.name, area.state)
        for zone in snapshot.zones:
            if zone.number in self._zones:
                self._zones[zone.number].update_state(zone.state, zone.name)
            else:
                self._zones[zone.number] = Zone(self._sender, zone.number, zone.name, state=zone.state)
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
