"""Programming pages (``?ZL``/``?Zl``, ``?Za``, ``?Zi``, ``?ZF``): read-only zone, area, output and device setup.

docs/protocol.md "Programming pages ``?Z…``". Each read decodes with the layout for the panel's cached firmware
level and returns a :class:`~pydmp.model.programming.ProgrammingScan`; malformed rows are counted, never
returned, and one count-only WARNING reports them.
"""

import functools
import logging
from collections.abc import AsyncIterator, Callable
from typing import Final

from ..exceptions import DMPInvalidResponseError
from ..model.programming import (
    AreaProgramming,
    DeviceProgramming,
    OutputProgramming,
    ProgrammingScan,
    ZoneProgramming,
)
from ..model.snapshot import FirmwareLevel
from ..session.paging import iter_numbered_rows
from ..session.session import Session
from ..wire import registry
from ..wire.layouts import NumberedPage
from ..wire.pages.programming import decode_area_page, decode_device_page, decode_output_page, decode_zone_page
from ..wire.spec import CommandSpec
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

_LAST_ZONE: Final = 999
_LAST_AREA: Final = 32
_LAST_DEVICE: Final = 96
_OUTPUT_PAGES: Final = 999
"""The ``?Zi`` walk's bound: each page's 3-digit last number must rise, so 999 pages cover outputs 001-999."""


async def _collect[T](spec: CommandSpec, pages: AsyncIterator[NumberedPage[T]]) -> ProgrammingScan[T]:
    """Every page's records and skipped count; one count-only WARNING when rows were skipped."""
    records: list[T] = []
    skipped = 0
    async for page in pages:
        records.extend(page.records)
        skipped += page.skipped
    if skipped:
        _LOGGER.warning("%s scan skipped %d malformed rows", "*" + min(spec.reply_codes), skipped)
    return ProgrammingScan(records=tuple(records), skipped=skipped)


async def _one_zone(session: Session, zone: int, level: FirmwareLevel) -> AsyncIterator[NumberedPage[ZoneProgramming]]:
    """``?ZL<NNN>``: one page that must hold exactly zone ``NNN``'s row, well-formed or counted as skipped.

    Raises:
        DMPInvalidParameterError: If ``zone`` is outside 1-999 (nothing is sent).
        DMPInvalidResponseError: If the reply holds no row, more than one, or another zone's row.
    """
    page = decode_zone_page(await session.expect_data(registry.ZONE_PROGRAMMING.build(zone=zone)), level=level)
    if page.last_number != zone or len(page.records) + page.skipped != 1:
        raise DMPInvalidResponseError(f"?ZL{zone:03d}: not zone {zone:03d}'s row")
    yield page


async def _output_pages(session: Session, level: FirmwareLevel) -> AsyncIterator[NumberedPage[OutputProgramming]]:
    """Walk ``?Zi``: ``?Zi001``, then ``?Zi<the page's last row number>`` until the number stops rising.

    The walk and its termination are inferred from firmware (**[bench]**, open item 7).

    The re-sent row comes back first and the decoder drops it, so each row is returned or counted once.

    Raises:
        DMPInvalidResponseError: If the walk does not end within 999 pages or a page cannot be decoded.
    """
    spec, number, repeat = registry.OUTPUT_PROGRAMMING, 1, None
    for _ in range(_OUTPUT_PAGES):
        page = decode_output_page(await session.expect_data(spec.build(start=number)), level=level, repeat=repeat)
        yield page
        if page.last_number is None or page.last_number <= number:
            return
        number = repeat = page.last_number
    raise DMPInvalidResponseError(f"?Zi scan did not end within {_OUTPUT_PAGES} pages")


class ProgrammingMixin(_PanelCore):
    """Zone, area, output and device programming reads."""

    async def _numbered[T](
        self, spec: CommandSpec, start: int, limit: int, decode: Callable[..., NumberedPage[T]]
    ) -> ProgrammingScan[T]:
        session = self._require_session()
        bound = functools.partial(decode, level=self.identity.firmware_level)
        return await _collect(spec, iter_numbered_rows(session, spec, start, limit=limit, decode=bound))

    async def get_zone_programming(self, *, zone: int | None = None) -> ProgrammingScan[ZoneProgramming]:
        """Read zone programming: every programmed zone (``?Zl001``, then ``?Zl<last+1>``), or one zone (``?ZL``).

        Each decoded zone's handle takes its type (:attr:`pydmp.Zone.zone_type`) and name once the read is
        complete; a skipped row leaves its handle unchanged. Field meanings are not yet checked against known
        programming (**[bench]**, open item 7).

        Args:
            zone: Read only this zone (1-999); an unprogrammed zone reads type ``UN``.

        Returns:
            The zones in panel order and the count of malformed rows skipped.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPInvalidParameterError: If ``zone`` is outside 1-999 (nothing is sent).
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a zone page, the pager does not advance, or ``?ZL``
                answers with no row or another zone's row (no handle is updated).
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level (none for 600 and up).
        """
        if zone is None:
            scan = await self._numbered(registry.ZONE_PROGRAMMING_LIST, 1, _LAST_ZONE, decode_zone_page)
        else:
            pages = _one_zone(self._require_session(), zone, self.identity.firmware_level)
            scan = await _collect(registry.ZONE_PROGRAMMING, pages)
        for record in scan.records:
            self._registry.zone(record.number).update_from_programming(record)
        return scan

    async def get_area_programming(self) -> ProgrammingScan[AreaProgramming]:
        """Read every programmed area (``?Za01``, then ``?Za<last+1>`` up to area 32).

        Field meanings are not yet checked against known programming (**[bench]**, open item 7).

        Returns:
            The areas in panel order and the count of malformed rows skipped.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a ``*Za`` page or the pager does not advance.
            DMPUnsupportedFirmwareError: If the panel's firmware level is below 100 or 600 and up (no ``?Za`` layout).
        """
        return await self._numbered(registry.AREA_PROGRAMMING, 1, _LAST_AREA, decode_area_page)

    async def get_output_programming(self) -> ProgrammingScan[OutputProgramming]:
        """Read output programming (``?Zi001``, then ``?Zi<last output>`` until a page brings no new output).

        The walk and its namespace are inferred from firmware (docs/protocol.md "``?Zi<NNN>`` outputs"; its
        termination **[bench]**, open item 7): rows run from output 001 in the panel's output order. Field
        meanings are not yet checked against known programming (**[bench]**, open item 7).

        Returns:
            The outputs in panel order and the count of malformed rows skipped.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a ``*Zi`` page or the walk does not end within 999 pages.
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level (none for 600 and up).
        """
        session = self._require_session()
        pages = _output_pages(session, self.identity.firmware_level)
        return await _collect(registry.OUTPUT_PROGRAMMING, pages)

    async def get_device_programming(self) -> ProgrammingScan[DeviceProgramming]:
        """Read every programmed device (``?ZF01``, then ``?ZF<last+1>`` up to device 96).

        Field meanings are not yet checked against known programming (**[bench]**, open item 7).

        Returns:
            The devices in panel order and the count of malformed rows skipped.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a ``*ZF`` page or the pager does not advance.
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level (none for 600 and up).
        """
        return await self._numbered(registry.DEVICE_PROGRAMMING, 1, _LAST_DEVICE, decode_device_page)
