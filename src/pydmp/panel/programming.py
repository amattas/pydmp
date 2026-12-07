"""Programming pages (``?ZL``/``?Zl``, ``?Za``, ``?Zi``, ``?ZF``, ``?ZG``, ``?ZK``, ``?ZH``, ``?ZQ``): read-only setup.

docs/protocol.md "Programming pages ``?Z…``". Each read checks that a layout covers the panel's cached firmware
level before it sends anything, decodes with that layout and returns a
:class:`~pydmp.model.programming.ProgrammingScan` (``?ZQ``: one record); malformed rows are counted, never
returned, and one count-only WARNING reports them.
"""

import functools
import logging
from collections.abc import AsyncIterator, Callable
from typing import Final

from ..exceptions import DMPInvalidResponseError
from ..model.output_options import OutputOptions
from ..model.programming import (
    AreaProgramming,
    DeviceProgramming,
    Holiday,
    KeyFob,
    OutputGroup,
    OutputProgramming,
    ProgrammingScan,
    ZoneProgramming,
)
from ..model.snapshot import FirmwareLevel
from ..session.paging import iter_numbered_rows
from ..session.session import Session
from ..wire import registry
from ..wire.layouts import LayoutTable, NumberedPage
from ..wire.pages.programming import (
    AREA_LAYOUTS,
    DEVICE_LAYOUTS,
    HOLIDAY_LAYOUTS,
    KEY_FOB_LAYOUTS,
    OUTPUT_GROUP_LAYOUTS,
    OUTPUT_LAYOUTS,
    OUTPUT_OPTIONS_LAYOUTS,
    ZONE_LAYOUTS,
    decode_area_page,
    decode_device_page,
    decode_holiday_half,
    decode_key_fob_page,
    decode_output_group_page,
    decode_output_options,
    decode_output_page,
    decode_zone_page,
)
from ..wire.spec import CommandSpec
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

_LAST_ZONE: Final = 999
_LAST_AREA: Final = 32
_LAST_DEVICE: Final = 96
_LAST_GROUP: Final = 20
_LAST_FOB: Final = 999
_HOLIDAY_HALVES: Final = ("1", "2")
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


async def _holiday_halves(session: Session, level: FirmwareLevel) -> AsyncIterator[NumberedPage[Holiday]]:
    """``?ZH1`` (slots 1-20), then ``?ZH2`` (slots 21-40); each reply must echo its request's half."""
    for half in _HOLIDAY_HALVES:
        data = await session.expect_data(registry.HOLIDAY_PROGRAMMING.build(half=half))
        if data.root != f"ZH{half}":
            raise DMPInvalidResponseError(f"?ZH{half}: a reply for the other half")
        yield decode_holiday_half(data, level=level)


class ProgrammingMixin(_PanelCore):
    """Zone, area, output, device, output-group, key-fob, holiday and output-option programming reads."""

    def _layout_level(self, layouts: LayoutTable[dict[str, str]]) -> FirmwareLevel:
        """The cached firmware level, once ``layouts`` is known to cover it (nothing is sent).

        Raises:
            DMPConnectionError: If not connected.
            DMPUnsupportedFirmwareError: If no layout of ``layouts`` covers the level.
        """
        self._require_session()
        level = self.identity.firmware_level
        layouts.select(level)
        return level

    async def _numbered[T](
        self,
        spec: CommandSpec,
        layouts: LayoutTable[dict[str, str]],
        limit: int,
        decode: Callable[..., NumberedPage[T]],
    ) -> ProgrammingScan[T]:
        bound = functools.partial(decode, level=self._layout_level(layouts))
        session = self._require_session()
        return await _collect(spec, iter_numbered_rows(session, spec, 1, limit=limit, decode=bound))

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
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level (none for 600 and up);
                nothing is sent.
        """
        if zone is None:
            scan = await self._numbered(registry.ZONE_PROGRAMMING_LIST, ZONE_LAYOUTS, _LAST_ZONE, decode_zone_page)
        else:
            pages = _one_zone(self._require_session(), zone, self._layout_level(ZONE_LAYOUTS))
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
            DMPUnsupportedFirmwareError: If the panel's firmware level is below 100 or 600 and up (no ``?Za``
                layout); nothing is sent.
        """
        return await self._numbered(registry.AREA_PROGRAMMING, AREA_LAYOUTS, _LAST_AREA, decode_area_page)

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
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level (none for 600 and up);
                nothing is sent.
        """
        level = self._layout_level(OUTPUT_LAYOUTS)
        pages = _output_pages(self._require_session(), level)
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
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level (none for 600 and up);
                nothing is sent.
        """
        return await self._numbered(registry.DEVICE_PROGRAMMING, DEVICE_LAYOUTS, _LAST_DEVICE, decode_device_page)

    async def get_output_groups(self) -> ProgrammingScan[OutputGroup]:
        """Read every output group with an output (``?ZG001``, then ``?ZG<last+1>`` up to group 20).

        Returns:
            The groups in number order and the count of malformed rows skipped.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a ``*ZG`` page or the pager does not advance.
            DMPUnsupportedFirmwareError: If no row layout covers the panel's firmware level (none for 600 and up);
                nothing is sent.
        """
        return await self._numbered(
            registry.OUTPUT_GROUP_PROGRAMMING, OUTPUT_GROUP_LAYOUTS, _LAST_GROUP, decode_output_group_page
        )

    async def get_key_fobs(self) -> ProgrammingScan[KeyFob]:
        """Read every programmed key fob (``?ZK001``, then ``?ZK<last+1>``).

        Returns:
            The key fobs in number order and the count of malformed records skipped.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers a page ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply is not a ``*ZK`` page or the pager does not advance.
            DMPUnsupportedFirmwareError: If no record layout covers the panel's firmware level (none for 600 and up);
                nothing is sent.
        """
        return await self._numbered(registry.KEY_FOB_PROGRAMMING, KEY_FOB_LAYOUTS, _LAST_FOB, decode_key_fob_page)

    async def get_holidays(self) -> ProgrammingScan[Holiday]:
        """Read the programmed holiday slots (``?ZH1`` slots 1-20, then ``?ZH2`` slots 21-40).

        Returns:
            The programmed slots in slot order (empty ``A0000`` slots are left out) and the count of malformed
            slots skipped.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers a half ``--``.
            DMPCommandNAKError: If the panel refuses a half.
            DMPInvalidResponseError: If a reply is not the requested 20-cell ``*ZH1``/``*ZH2`` half.
            DMPUnsupportedFirmwareError: If the panel's firmware level is below 100 or 600 and up (no ``?ZH``
                layout); nothing is sent.
        """
        level = self._layout_level(HOLIDAY_LAYOUTS)
        pages = _holiday_halves(self._require_session(), level)
        return await _collect(registry.HOLIDAY_PROGRAMMING, pages)

    async def get_output_options(self) -> OutputOptions:
        """Read the output options record (``?ZQ``): cutoff outputs, saver temperatures and output assignments.

        Returns:
            The options; a role the panel's firmware level does not send is ``None``.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPCommandNAKError: If the panel refuses the request.
            DMPInvalidResponseError: If the reply is not a ``*ZQ`` record of the level's length or a field is malformed.
            DMPUnsupportedFirmwareError: If no record layout covers the panel's firmware level (none for 600 and up);
                nothing is sent.
        """
        level = self._layout_level(OUTPUT_OPTIONS_LAYOUTS)
        data = await self._require_session().expect_data(registry.OUTPUT_OPTIONS_PROGRAMMING.build())
        return decode_output_options(data, level=level)
