"""Paged queries over one :class:`~pydmp.session.session.Session` (docs/protocol.md "Status queries").

Each helper is an async generator of decoded :class:`~pydmp.wire.pages.scans.ScanPage` values. It sends one
request at a time, holds the command's cursor group for the whole scan ("Session": ``?WA``, ``?WB`` and
``?WX`` share cursor state, so another scan waits instead of interleaving) and raises once a scan exceeds its
page bound. The cursor lock is not re-entrant: never iterate a helper inside ``session.cursor()``. Consume a
helper to the end, or close it (``contextlib.aclosing``), so the cursor is released. :func:`iter_numbered_rows`
walks the numbered queries (``?P=``, ``?U``) instead, yielding :class:`~pydmp.wire.layouts.NumberedPage` values.
"""

import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Hashable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import final

from ..exceptions import DMPInvalidResponseError
from ..wire.layouts import NumberedPage
from ..wire.pages.scans import ScanPage
from ..wire.replies import Data
from ..wire.spec import CommandSpec, Request
from .session import Session

_ROOT_WIDTH = 3  # class + 2-letter root, e.g. "?WB"


def _no_resume(page: object) -> None:
    """The default :attr:`ResendWalk.resume`: a page with malformed records steps from its last new record."""
    del page


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ResendWalk[T, K: Hashable]:
    """How :func:`iter_resend_last` walks a stateless query.

    Attributes:
        key: The walk key of a record (a record whose key was seen is a duplicate and dropped).
        step: The next request's field value from the last new key, or ``None`` to stop (``?WA``: last + 1
            up to 32; ``?WQ``: the last selector itself).
        decode: Decodes one ``Data.payload`` into a page.
        max_pages: Requests to send at most.
        resume: The key to step from when a page that does not end the walk has malformed records
            (``?WA``: ``ScanPage.resume``, the last readable ``aa``); ``None`` steps from the last new
            record instead. The default always returns ``None`` (``?WQ``).
        end_on_repeat: Whether a page that is not an end page and has neither a new nor a malformed record
            ends the walk (``?WQ``: done when nothing new comes back) or raises (``?WA``, whose only end
            signal is ``*WA--``).
    """

    key: Callable[[T], K]
    step: Callable[[K], object | None]
    decode: Callable[[str], ScanPage[T]]
    max_pages: int
    resume: Callable[[ScanPage[T]], K | None] = field(default=_no_resume)
    end_on_repeat: bool = True


def _unended(body: str, max_pages: int) -> DMPInvalidResponseError:
    return DMPInvalidResponseError(f"{body[:_ROOT_WIDTH]} scan did not end within {max_pages} pages")


def _fresh[T, K: Hashable](page: ScanPage[T], walk: ResendWalk[T, K], seen: set[K]) -> tuple[T, ...]:
    """The page's records whose key was not seen before, the first of a key repeated on the page only."""
    fresh: list[T] = []
    for record in page.records:
        if (key := walk.key(record)) not in seen:
            seen.add(key)
            fresh.append(record)
    return tuple(fresh)


def _next_key[T, K: Hashable](page: ScanPage[T], fresh: tuple[T, ...], walk: ResendWalk[T, K]) -> K | None:
    """The key the next request steps from, or ``None`` to stop.

    A page with malformed records steps from the walk's resume key (so a trailing bad row is not read
    twice), else from its last new record; any other page steps from its last new record and stops when
    it has none (or raises, for a walk that does not end on a repeat).

    Raises:
        DMPInvalidResponseError: If the page has malformed records only and no key to resume from, or holds
            only already-listed records in a walk that does not end on a repeat.
    """
    last = walk.key(fresh[-1]) if fresh else None
    if not page.skipped:
        if last is None and not walk.end_on_repeat:
            raise DMPInvalidResponseError("scan page repeated already-listed records")
        return last
    key = walk.resume(page)
    if key is None:
        key = last
    if key is None:
        raise DMPInvalidResponseError("scan page had no readable row before its end page")
    return key


def _hold(session: Session, spec: CommandSpec) -> AbstractAsyncContextManager[None]:
    """The spec's cursor group, held for the whole walk; nothing for a command without one."""
    return contextlib.nullcontext() if spec.cursor is None else session.cursor(spec.cursor)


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
    if seed.spec.cursor is None or cont.spec.cursor is not seed.spec.cursor:
        raise ValueError(f"{seed.spec.name}/{cont.spec.name}: a cursor scan needs one shared cursor group")
    async with _hold(session, seed.spec):
        request = seed
        for _ in range(max_pages):
            page = decode((await session.expect_data(request)).payload)
            yield page
            if page.end:
                return
            request = cont
    raise _unended(seed.body, max_pages)


async def iter_resend_last[T, K: Hashable](
    session: Session, spec: CommandSpec, start: object, walk: ResendWalk[T, K]
) -> AsyncIterator[ScanPage[T]]:
    """Walk a stateless query by re-sending it from the last record (``?WA<last+1>``, ``?WQ<last>``).

    The walk stops after an end page, when ``walk.step`` returns ``None``, or (``walk.end_on_repeat``) on a
    page with neither a new key nor a malformed record; a page with malformed records steps from
    ``walk.resume`` when it gives a key. The spec's cursor group, if any, is held for the whole walk.

    Args:
        session: The logged-in session.
        spec: A spec with exactly one field, the start value.
        start: The first request's field value.
        walk: The walk rules.

    Yields:
        Every page, keeping only the first record of each key.

    Raises:
        ValueError: If ``spec`` does not have exactly one field (nothing is sent).
        DMPInvalidParameterError: If ``start`` or a stepped value is not valid for the field.
        DMPInvalidResponseError: If the walk does not end within ``walk.max_pages``, a reply is not this
            command's data, a page cannot be decoded, a page of malformed rows gives no key to resume from,
            a page without a new record steps to a repeat of the request just sent, or a page of
            already-listed records comes in a walk that does not end on a repeat.
        DMPCommandRejectedError: If the panel answers ``--``.
        DMPCommandNAKError: If the panel refuses a page.
        DMPConnectionError: If the session is closed or the connection fails.
    """
    if len(spec.fields) != 1:
        raise ValueError(f"{spec.name}: a resend walk needs exactly one field")
    name = spec.fields[0].name
    seen: set[K] = set()
    value: object | None = start
    async with _hold(session, spec):
        for _ in range(walk.max_pages):
            sent = value
            page = walk.decode((await session.expect_data(spec.build(**{name: sent}))).payload)
            fresh = _fresh(page, walk, seen)
            yield ScanPage(fresh, end=page.end, skipped=page.skipped, resume=page.resume)
            if page.end or (key := _next_key(page, fresh, walk)) is None or (value := walk.step(key)) is None:
                return
            if value == sent and not fresh:  # a stateless query answers the same request with the same page
                raise DMPInvalidResponseError(f"{spec.template[:_ROOT_WIDTH]} walk did not advance past {sent!r}")
    raise _unended(spec.template, walk.max_pages)


async def iter_numbered_rows[T](
    session: Session,
    spec: CommandSpec,
    start: int,
    *,
    limit: int,
    decode: Callable[[Data], NumberedPage[T]],
    held: bool = False,
) -> AsyncGenerator[NumberedPage[T], None]:
    """Walk a numbered query by re-sending it from ``<last + 1>`` (``?P=<NNNN>``, ``?U<NNN>``, ``?EI<NNNNN>``).

    One request at a time ("Framing": never pipeline), each answered before the next is built; the spec's
    cursor group, if any, is held for the whole walk. The walk stops after a page with no row or whose last
    number is at least ``limit``, so nothing above ``limit`` is ever requested.

    Args:
        session: The logged-in session.
        spec: A spec with exactly one field, the start number.
        start: The first request's number.
        limit: The highest number the query serves (9999 users, 100 profiles).
        decode: Decodes one reply into a page; checks the reply's root.
        held: The caller already holds the spec's cursor group (``?EI`` pages the ``?EM`` window opened
            under it); the walk does not take it again (the lock is not re-entrant).

    Yields:
        Every page, in order.

    Raises:
        ValueError: If ``spec`` does not have exactly one field (nothing is sent).
        DMPInvalidResponseError: If a page's last number is below the number it was requested from (the pager
            would not advance), a reply is not this command's data or a page cannot be decoded.
        DMPUnsupportedFirmwareError: If ``decode`` has no row layout for the panel's firmware.
        DMPCommandRejectedError: If the panel answers ``--``.
        DMPCommandNAKError: If the panel refuses a page.
        DMPConnectionError: If the session is closed or the connection fails.
    """
    if len(spec.fields) != 1:
        raise ValueError(f"{spec.name}: a numbered walk needs exactly one field")
    name, number = spec.fields[0].name, start
    async with contextlib.nullcontext() if held else _hold(session, spec):
        while True:
            page = decode(await session.expect_data(spec.build(**{name: number})))
            yield page
            if page.last_number is None or page.last_number >= limit:
                return
            if page.last_number < number:
                raise DMPInvalidResponseError(f"{spec.name}: a page whose last row is before its start")
            number = page.last_number + 1
