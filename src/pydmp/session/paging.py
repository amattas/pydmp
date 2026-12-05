"""Paged status scans over one :class:`~pydmp.session.session.Session` (docs/protocol.md "Status queries").

Each helper is an async generator of decoded :class:`~pydmp.wire.pages.scans.ScanPage` values. It sends one
request at a time, holds the command's cursor group for the whole scan ("Session": ``?WA``, ``?WB`` and
``?WX`` share cursor state, so another scan waits instead of interleaving) and raises once a scan exceeds its
page bound. The cursor lock is not re-entrant: never iterate a helper inside ``session.cursor()``. Consume a
helper to the end, or close it (``contextlib.aclosing``), so the cursor is released.
"""

from collections.abc import AsyncIterator, Callable

from ..exceptions import DMPInvalidResponseError
from ..wire.pages.scans import ScanPage
from ..wire.spec import Request
from .session import Session

_ROOT_WIDTH = 3  # class + 2-letter root, e.g. "?WB"


def _unended(request: Request, max_pages: int) -> DMPInvalidResponseError:
    return DMPInvalidResponseError(f"{request.body[:_ROOT_WIDTH]} scan did not end within {max_pages} pages")


async def iter_cursor_pages[T](
    session: Session,
    seed: Request,
    cont: Request,
    *,
    max_pages: int,
    decode: Callable[[str], ScanPage[T]],
) -> AsyncIterator[ScanPage[T]]:
    """Send ``seed``, then ``cont`` until a page ends the scan (e.g. ``?WB**Y001``, bare ``?WB``, ``*WB-``).

    The cursor group is ``seed.spec.cursor``; it is held from the seed to the end page.

    Args:
        session: The logged-in session.
        seed: The first request.
        cont: The continuation request.
        max_pages: Pages to read at most, end page included.
        decode: Decodes one ``Data.payload`` into a page.

    Yields:
        Every page, the end page last.

    Raises:
        ValueError: If ``seed`` and ``cont`` do not share one cursor group (nothing is sent).
        DMPInvalidResponseError: If no page ends the scan within ``max_pages``, a reply is not this
            command's data or a page cannot be decoded.
        DMPCommandRejectedError: If the panel answers ``--``.
        DMPCommandNAKError: If the panel refuses a page.
        DMPConnectionError: If the session is closed or the connection fails.
    """
    group = seed.spec.cursor
    if group is None or cont.spec.cursor is not group:
        raise ValueError(f"{seed.spec.name}/{cont.spec.name}: a cursor scan needs one shared cursor group")
    async with session.cursor(group):
        request = seed
        for _ in range(max_pages):
            page = decode((await session.expect_data(request)).payload)
            yield page
            if page.end:
                return
            request = cont
    raise _unended(seed, max_pages)
