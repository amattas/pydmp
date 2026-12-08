"""Status scans: areas (``?WA``), zones (``?WB``), outputs (``?WQ``) and the entity lookups built on them."""

import dataclasses
import logging
from collections.abc import AsyncIterator, Mapping
from typing import Final

from ..entities import Area, Output, Zone
from ..model.snapshot import AreaInfo, OutputInfo, PanelSnapshot
from ..session.paging import ResendWalk, iter_cursor_pages, iter_resend_last
from ..session.session import Session
from ..wire import registry
from ..wire.fields import AREA_MAX
from ..wire.pages.scans import ScanPage, decode_wa_page, decode_wb_page, decode_wq_page
from .core import _PanelCore
from .system import read_system_status

_LOGGER = logging.getLogger(__name__)

_ZONE_PAGES: Final = 999 + AREA_MAX + 2
"""Page bound of one ``?WB`` scan: pages hold at most 11 records and about 144 bytes (Zones ?WB), so the bound
assumes one record per page (each zone and area header), plus the 24-hour phase start and the end page."""
_OUTPUT_PAGES: Final = 999 + 96 + 1
"""Page bound of one ``?WQ`` walk: every page that continues the walk adds at least one of the 999 + 96
selectors ``decode_wq_page`` accepts, so a correct walk ends within this bound."""


def _number(item: AreaInfo | Area | Zone) -> int:
    return item.number


def _next_area(last: int) -> int | None:
    """``?WA<last+1>``; ``None`` past the last area, so ``?WA33`` is never built."""
    return last + 1 if last < AREA_MAX else None


def _resume_area(page: ScanPage[AreaInfo]) -> int | None:
    return page.resume


def _selector(output: OutputInfo) -> str:
    return output.selector


def _resend(last: str) -> str:
    """``?WQ<last selector>``: the page restarts at that row, which the walk drops as a repeat.

    The re-send-last paging is docs/protocol.md open item 4 **[bench]**.
    """
    return last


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
_OUTPUT_WALK: Final = ResendWalk(key=_selector, step=_resend, decode=decode_wq_page, max_pages=_OUTPUT_PAGES)
"""Outputs ``?WQ<sss>``: stateless, so no cursor; ends on ``*WQ---`` or a page with no new selector
(re-send-last paging: docs/protocol.md open item 4 **[bench]**)."""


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


async def _scan_areas_and_zones(session: Session) -> PanelSnapshot:
    """``?WA01`` then ``?WA<last+1>`` until ``*WA--``; ``?WB**Y001`` then bare ``?WB`` until ``*WB-``."""
    areas = await _collect(iter_resend_last(session, registry.AREA_STATUS, 1, _AREA_WALK), "?WA")
    seed, cont = registry.ZONE_SCAN_START.build(start=1), registry.ZONE_SCAN_NEXT.build()
    zone_pages = iter_cursor_pages(session, seed, cont, max_pages=_ZONE_PAGES, decode=decode_wb_page)
    return PanelSnapshot(areas=areas, zones=await _collect(zone_pages, "?WB"))


async def _scan_outputs(session: Session) -> tuple[OutputInfo, ...]:
    """``?WQ001``, then ``?WQ<last selector>`` with the repeated row dropped, until nothing new comes back.

    The re-send-last paging is docs/protocol.md open item 4 **[bench]**.
    """
    return await _collect(iter_resend_last(session, registry.OUTPUT_STATUS, 1, _OUTPUT_WALK), "?WQ")


async def update_status_body(panel: "StatusMixin") -> None:
    """The deprecated ``update_status()`` of both facades: the 1.x scope, areas and zones only.

    ``DMPPanel.update_status`` and ``DMPPanelSync.update_status`` each warn at their caller, then run this.
    It sends no ``?WQ``, so an output failure cannot fail a 1.x caller's area and zone update.

    Args:
        panel: The panel to read.

    Raises:
        DMPConnectionError: If not connected or the connection fails.
        DMPCommandError: If the panel refuses a page (``--`` or a ``-`` token).
        DMPInvalidResponseError: If a reply cannot be decoded or answers another command.
    """
    await panel._read(full=False)  # noqa: SLF001 - the deprecated alias of StatusMixin.refresh


class StatusMixin(_PanelCore):
    """Area, zone and output status, and the entity registry's public face.

    ``refresh()`` reads the panel; ``area(n)``, ``zone(n)`` and ``output(selector)`` return the one live
    handle per number or selector, updated in place by every refresh.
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

    def output(self, selector: int | str) -> Output:
        """Output ``selector``: one live handle per selector, made on first use.

        Args:
            selector: An output number 1-999 or a selector string ``"001"``, ``"D01"`` (door) or ``"F05"``
                (favorite, 01-20); ``1`` and ``"001"`` are the same handle.

        Raises:
            DMPInvalidParameterError: If the selector is none of those.
        """
        return self._registry.output(selector)

    @property
    def areas(self) -> Mapping[int, Area]:
        """Every area handle by number (read-only; a held view never changes size)."""
        return self._registry.areas

    @property
    def zones(self) -> Mapping[int, Zone]:
        """Every zone handle by number (read-only; a held view never changes size)."""
        return self._registry.zones

    @property
    def outputs(self) -> Mapping[str, Output]:
        """Every output handle by canonical selector (read-only; a held view never changes size)."""
        return self._registry.outputs

    async def refresh(self) -> PanelSnapshot:
        """Read every area, zone and output and the system status, and update the live handles.

        Areas come from ``?WA01``, then ``?WA<last+1>`` until ``*WA--``; zones from ``?WB**Y001``, then bare
        ``?WB`` until the empty page ``*WB-``; outputs from ``?WQ001``, then ``?WQ<last selector>`` until a
        page brings no new output (docs/protocol.md open item 4 **[bench]**); then one ``?WS``. Only this and
        :meth:`get_outputs` send ``?WQ``. The area and zone scans each hold the status cursor, so never call this
        inside ``session.cursor()``. The handles are updated in one step after every scan succeeded: a
        failed or cancelled refresh changes none of them.

        Returns:
            The snapshot.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPSessionExpiredError: If the panel answers ``+V``.
            DMPInvalidResponseError: If a reply cannot be decoded or answers another command, a ``?WA`` page
                of malformed rows gives no area number to go on from, a ``?WA`` page lists only areas already
                listed, or a scan does not end within its page bound (33 ``?WA`` pages, 1033 ``?WB`` pages,
                1096 ``?WQ`` pages).
        """
        return await self._read(full=True)

    async def _read(self, *, full: bool) -> PanelSnapshot:
        """Scan areas and zones, then (``full``) outputs and ``?WS``; apply the snapshot to the handles in one step.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply cannot be decoded or a scan does not end within its bound.
        """
        session = self._require_session()
        snapshot = await _scan_areas_and_zones(session)
        if full:
            outputs = await _scan_outputs(session)
            snapshot = dataclasses.replace(snapshot, outputs=outputs, system=await read_system_status(session))
        self._registry.apply(snapshot)
        self._last_snapshot = snapshot
        _LOGGER.debug(
            "Read: %d areas, %d zones, %d outputs", len(snapshot.areas), len(snapshot.zones), len(snapshot.outputs)
        )
        return snapshot

    async def _scanned(self) -> PanelSnapshot:
        """The last read on this connection; reads areas and zones first (no ``?WQ``, once for concurrent callers).

        Raises:
            DMPConnectionError: If not connected.
        """
        self._require_session()
        async with self._scan_lock:
            if self._last_snapshot is None:
                # The 1.x getters keep the ?WA + ?WB scope: an output-paging failure cannot fail an area/zone lookup.
                return await self._read(full=False)
            return self._last_snapshot

    async def get_areas(self) -> list[Area]:
        """Get every enabled area (from ``?WA``); reads areas and zones first (no ``?WQ``) on a new connection.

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
        """Get every zone the panel lists; reads areas and zones first (no ``?WQ``) on a new connection.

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
        """Read every output the panel lists (one ``?WQ`` walk) and update their live handles.

        The walk re-sends the last selector of each page (docs/protocol.md open item 4 **[bench]**).

        Returns:
            The live handles, in the panel's walk order (on-board, wireless, LX-Bus, then doors); ``[]``
            when the panel lists no output.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPSessionExpiredError: If the panel answers ``+V``.
            DMPInvalidResponseError: If a reply cannot be decoded, answers another command, or the walk does
                not end within 1096 pages.
        """
        outputs = await _scan_outputs(self._require_session())
        self._registry.apply(PanelSnapshot(outputs=outputs))
        return [self._registry.output(info.selector) for info in outputs]

    async def get_output(self, selector: int | str) -> Output:
        """The live handle of one output (made on first use; nothing is sent).

        Args:
            selector: An output number 1-999 or a selector string ``"001"``, ``"D01"`` or ``"F05"``.

        Returns:
            The handle, as :meth:`output` returns it.

        Raises:
            DMPInvalidParameterError: If the selector is invalid.
        """
        return self._registry.output(selector)
