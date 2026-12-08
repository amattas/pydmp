"""Two-range programming walks: ``?Zl`` zones over their slots and ``?ZF`` devices (dense, then 17-96).

docs/protocol.md "``?ZL<NNN>`` one zone / ``?Zl<NNN>`` list" and "``?ZF<NN>`` device setup". No page links the
two ranges, so the walk moves to the second range after a page with no row (or ``?ZF``'s short reply).
"""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Final

from ..exceptions import DMPCommandRejectedError, DMPInvalidResponseError
from ..session.session import Session
from ..wire.layouts import NumberedPage
from ..wire.replies import Data
from ..wire.spec import CommandSpec

_ONBOARD_ZONES: Final = 10
_KEYPAD_ZONES: Final = 4
_FIRST_LX_BUS_ZONE: Final = 500


def _next_zone(last: int) -> int:
    """The first number after zone ``last`` that can have a zone slot.

    On-board 1-10 and LX-Bus 500-999 run on; keypad-bus zones are ``k1``-``k4``, so 010 and ``k4`` are followed
    by the next decade's ``1``, and the decades by 500 (docs/protocol.md "``?ZL<NNN>`` one zone / ``?Zl<NNN>``
    list").
    """
    if last < _ONBOARD_ZONES or last >= _FIRST_LX_BUS_ZONE or last % 10 < _KEYPAD_ZONES:
        return last + 1
    return min((last // 10 + 1) * 10 + 1, _FIRST_LX_BUS_ZONE)


@dataclass(frozen=True, slots=True, kw_only=True)
class TwoRanges:
    """A numbered walk from 1 over two ranges that no page links: ``?Zl`` zones and ``?ZF`` devices.

    Attributes:
        second: The first number of the second range (zone 500, device 17).
        limit: The highest number the page serves.
        step: The next request's number after a page's last row number.
        short_reply: Whether a ``--`` answer to a request after the first, below ``second``, ends the first
            range (``?ZF``'s short reply).
    """

    second: int
    limit: int
    step: Callable[[int], int]
    short_reply: bool = False

    def after(self, number: int, last: int | None) -> int | None:
        """The next request's number after a page requested from ``number`` whose last row is ``last``.

        A page with no row moves the walk to the second range, or ends it there; numbers always rise.

        Raises:
            DMPInvalidResponseError: If ``last`` is before ``number`` (the walk would not advance).
        """
        if last is None:
            return self.second if number < self.second else None
        if last >= self.limit:
            return None
        if last < number:
            raise DMPInvalidResponseError("a programming page whose last row is before its start")
        return self.step(last)


ZONE_WALK: Final = TwoRanges(second=_FIRST_LX_BUS_ZONE, limit=999, step=_next_zone)
DEVICE_WALK: Final = TwoRanges(second=17, limit=96, step=lambda last: last + 1, short_reply=True)


async def _page_or_short[T](
    session: Session, spec: CommandSpec, number: int, decode: Callable[[Data], NumberedPage[T]], *, short: bool
) -> NumberedPage[T] | None:
    """One page from ``number``; ``None`` for a ``--`` answer when ``short`` allows it."""
    try:
        data = await session.expect_data(spec.build(start=number))
    except DMPCommandRejectedError:
        if not short:
            raise
        return None
    return decode(data)


async def two_range_pages[T](
    session: Session, spec: CommandSpec, walk: TwoRanges, decode: Callable[[Data], NumberedPage[T]]
) -> AsyncIterator[NumberedPage[T]]:
    """Walk ``spec`` from 1 as ``walk`` says, one request at a time.

    Raises:
        DMPInvalidResponseError: If a page's last row is before its start, a reply is not this page's data or
            a page cannot be decoded.
        DMPCommandRejectedError: If the panel answers ``--`` other than ``walk``'s short reply.
        DMPCommandNAKError: If the panel refuses a page.
        DMPConnectionError: If the session is closed or the connection fails.
    """
    number: int | None = 1
    while number is not None:
        short = walk.short_reply and 1 < number < walk.second
        page = await _page_or_short(session, spec, number, decode, short=short)
        if page is not None:
            yield page
        number = walk.after(number, None if page is None else page.last_number)
