"""Status scans: areas (``?WA``), zones (``?WB``), outputs (``?WQ``) and the entity lookups built on them."""

import logging
from collections.abc import AsyncIterator, Mapping
from typing import Final

from ..entities import Area, Output, Zone
from ..model.snapshot import AreaInfo, PanelSnapshot
from ..session.paging import ResendWalk, iter_cursor_pages, iter_resend_last
from ..wire import registry
from ..wire.fields import AREA_MAX
from ..wire.pages._legacy import parse_outputs
from ..wire.pages.scans import ScanPage, decode_wa_page, decode_wb_page
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

_OUTPUT_MAX: Final = 999
_ZONE_PAGES: Final = 999 + AREA_MAX + 2
"""Page bound of one ``?WB`` scan: pages hold at most 11 records and about 144 bytes (Zones ?WB), so the bound
assumes one record per page (each zone and area header), plus the 24-hour phase start and the end page."""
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


def _number(item: AreaInfo | Area | Zone | Output) -> int:
    return item.number


def _next_area(last: int) -> int | None:
    """``?WA<last+1>``; ``None`` past the last area, so ``?WA33`` is never built."""
    return last + 1 if last < AREA_MAX else None


def _resume_area(page: ScanPage[AreaInfo]) -> int | None:
    return page.resume


_AREA_WALK: Final = ResendWalk(
    key=_number,
    step=_next_area,
    decode=decode_wa_page,
    max_pages=AREA_MAX + 1,
    resume=_resume_area,
    end_on_repeat=False,
)
"""Areas ``?WA<aa>``: ``?WA<last+1>`` from the page's last new area until ``*WA--``; a page with malformed rows
steps from its last readable ``aa``, and a page of already-listed rows or a step that repeats the request just
sent raises. The walk is bounded at 33 pages."""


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


async def update_status_body(panel: "StatusMixin") -> None:
    """The deprecated ``update_status()`` of both facades: one refresh, no result.

    ``DMPPanel.update_status`` and ``DMPPanelSync.update_status`` each warn at their caller, then run this.

    Args:
        panel: The panel to refresh.

    Raises:
        DMPConnectionError: If not connected or the connection fails.
        DMPCommandError: If the panel refuses a page (``--`` or a ``-`` token).
        DMPInvalidResponseError: If a reply cannot be decoded or answers another command.
    """
    await panel.refresh()


class StatusMixin(_PanelCore):
    """Area, zone and output status, and the entity registry's public face.

    ``refresh()`` reads the panel; ``area(n)``, ``zone(n)`` and ``output(n)`` return the one live handle per
    number, updated in place by every refresh.
    """

    def area(self, number: int) -> Area:
        """Area ``number`` (1-32): one live handle per number, made on first use, ``state`` ``None`` until read.

        Raises:
            DMPInvalidParameterError: If the number is outside 1-32.
        """
        return self._registry.area(number)

    def zone(self, number: int) -> Zone:
        """Zone ``number`` (1-999): one live handle per number, made on first use, ``state`` ``None`` until read.

        Raises:
            DMPInvalidParameterError: If the number is outside 1-999.
        """
        return self._registry.zone(number)

    def output(self, number: int) -> Output:
        """Output ``number`` (1-999): one live handle per number, made on first use.

        Raises:
            DMPInvalidParameterError: If the number is outside 1-999.
        """
        return self._registry.output(number)

    @property
    def areas(self) -> Mapping[int, Area]:
        """Every area handle by number (read-only; a held view never changes size)."""
        return self._registry.areas

    @property
    def zones(self) -> Mapping[int, Zone]:
        """Every zone handle by number (read-only; a held view never changes size)."""
        return self._registry.zones

    @property
    def outputs(self) -> Mapping[int, Output]:
        """Every output handle by number (read-only; a held view never changes size)."""
        return self._registry.outputs

    async def refresh(self) -> PanelSnapshot:
        """Read every area and zone from the panel and update the live handles.

        Areas come from ``?WA01``, then ``?WA<last+1>`` until ``*WA--``; zones from ``?WB**Y001``, then bare
        ``?WB`` until the empty page ``*WB-``. The two scans run one after the other, each holding the status
        cursor, so never call this inside ``session.cursor()``. The handles are updated in one step after
        both scans succeeded: a failed or cancelled refresh changes none of them.

        Returns:
            The snapshot.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPSessionExpiredError: If the panel answers ``+V``.
            DMPInvalidResponseError: If a reply cannot be decoded or answers another command, a ``?WA`` page
                of malformed rows gives no area number to go on from, a ``?WA`` page lists only areas already
                listed, or a scan does not end within its page bound (33 ``?WA`` pages, 1033 ``?WB`` pages).
        """
        session = self._require_session()
        areas = await _collect(iter_resend_last(session, registry.AREA_STATUS, 1, _AREA_WALK), "?WA")
        seed, cont = registry.ZONE_SCAN_START.build(start=1), registry.ZONE_SCAN_NEXT.build()
        zone_pages = iter_cursor_pages(session, seed, cont, max_pages=_ZONE_PAGES, decode=decode_wb_page)
        snapshot = PanelSnapshot(areas=areas, zones=await _collect(zone_pages, "?WB"))
        self._registry.apply(snapshot)
        self._last_snapshot = snapshot
        _LOGGER.debug("Refreshed: %d areas, %d zones", len(snapshot.areas), len(snapshot.zones))
        return snapshot

    async def _scanned(self) -> PanelSnapshot:
        """The last refresh on this connection; refreshes first (once for concurrent callers) when there has been none.

        Raises:
            DMPConnectionError: If not connected.
        """
        self._require_session()
        async with self._scan_lock:
            return self._last_snapshot if self._last_snapshot is not None else await self.refresh()

    async def get_areas(self) -> list[Area]:
        """Get every enabled area (from ``?WA``), refreshing first if this connection has not.

        Returns:
            The live handles of the areas the last refresh listed, by number.

        Raises:
            DMPConnectionError: If not connected
        """
        snapshot = await self._scanned()
        return sorted((self._registry.area(info.number) for info in snapshot.areas), key=_number)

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
        if number not in {info.number for info in (await self._scanned()).areas}:
            raise KeyError(f"Area {number} not found")
        return self._registry.area(number)

    async def get_zones(self) -> list[Zone]:
        """Get every zone the panel lists, refreshing first if this connection has not.

        Returns:
            The live handles of the zones the last refresh listed, by number.

        Raises:
            DMPConnectionError: If not connected
        """
        snapshot = await self._scanned()
        return sorted((self._registry.zone(info.number) for info in snapshot.zones), key=_number)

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
        if number not in {info.number for info in (await self._scanned()).zones}:
            raise KeyError(f"Zone {number} not found")
        return self._registry.zone(number)

    async def get_outputs(self) -> list[Output]:
        """Get all known outputs; outputs 1-4 are created on demand.

        Prefer calling update_output_status() first to populate real states from the panel.

        Returns:
            List of Output objects
        """
        for number in _DEFAULT_OUTPUTS:
            self._registry.output(number)
        return sorted(self._registry.outputs.values(), key=_number)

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
        return self._registry.output(number)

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
            if (number := _output_number(selector)) is not None:
                self._registry.output(number).update_state(_OUTPUT_STATE.get(out.mode, ""), out.name or None)


def _output_number(selector: str) -> int | None:
    """The 1-999 number of a ``*WQ`` row, or ``None`` (logged, never the row) for a malformed one."""
    digits = selector.strip()
    if digits.isascii() and digits.isdigit() and 1 <= int(digits) <= _OUTPUT_MAX:
        return int(digits)
    _LOGGER.debug("Skipping an output row with a malformed number")
    return None
