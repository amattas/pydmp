"""Event history: the ``?EM`` window and its ``?EI`` pages (docs/protocol.md "Get time / event history")."""

import contextlib
import dataclasses
import logging
from collections.abc import Iterable
from typing import Final

from ..events.frame import message_from_body, parse_history_row
from ..events.model import EventHistory, ParsedEvent
from ..events.parser import parse_s3_message
from ..exceptions import DMPInvalidResponseError
from ..model.history import HistoryWindow
from ..session.paging import iter_numbered_rows
from ..session.session import Session
from ..wire import registry
from ..wire.pages.history import decode_history_page
from ..wire.pages.system import decode_em_header
from ..wire.spec import CursorGroup
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

_FIRST_INDEX: Final = 0
"""**[bench]** (open item 6): the ``?EI`` index of a window's first row ("``?EI<NNNNN>`` from ``00000``")."""


def _replayed(rows: Iterable[str]) -> list[ParsedEvent]:
    """Parse history rows into events, every one ``is_replay=True``; an unreadable row is left out."""
    events: list[ParsedEvent] = []
    for row in rows:
        try:
            frame = parse_history_row(row)
        except DMPInvalidResponseError:
            continue
        message = message_from_body(
            frame.account_field.decode("latin-1"), frame.body, minutes_ago=frame.minutes_ago or 0
        )
        # History is never live, whatever its age: the live rule (minutes_ago > 0) would call an age-0 row live.
        events.append(dataclasses.replace(parse_s3_message(message), is_replay=True))
    return events


async def _walk(session: Session, count: int) -> tuple[list[str], int]:
    """Page ``?EI`` from the first index under the held history cursor: at most ``count`` rows.

    The walk stops on ``-----``, once ``count`` rows are read, or when the index reaches the count ("Get time /
    event history" step 3), so rows dropped from a page do not end it early; rows past ``count`` are dropped.

    Returns:
        The rows read, and the number of pages whose remainder could not be split.
    """
    rows: list[str] = []
    skipped = 0
    pages = iter_numbered_rows(
        session, registry.EVENT_ROWS, _FIRST_INDEX, limit=_FIRST_INDEX + count, decode=decode_history_page, held=True
    )
    async with contextlib.aclosing(pages):
        async for page in pages:
            rows.extend(page.records[: count - len(rows)])
            skipped += page.skipped
            if len(rows) >= count:
                break
    return rows, skipped


class HistoryMixin(_PanelCore):
    """``get_event_history()`` (normal tier)."""

    async def get_event_history(self, window: HistoryWindow) -> EventHistory:
        """Read the events of a window: ``?EM<m><UUUUU><LLLLL>``, then ``?EI<NNNNN>`` pages on the same session.

        The window and every page run under one hold of the history cursor, so a clock read (also ``?EM``,
        which replaces the window) never lands between pages. One round trip per page; narrow the window to
        bound the walk. At most ``count`` rows are kept; unreadable rows are skipped with one count-only WARNING.

        Args:
            window: The window: bounds in minutes ago (0-65535) and the buffer.

        Returns:
            The panel's count and the events read, each ``is_replay=True``; never pass them to ``apply_event``.

        Raises:
            DMPInvalidParameterError: If a bound is not an ``int`` 0-65535 or the buffer is not ``S`` or ``D``
                (nothing is sent).
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPConnectionError: If not connected, or the connection fails.
            DMPSessionExpiredError: If the session expires during the walk (the window is gone with it).
            DMPInvalidResponseError: If a reply is malformed, answers another command or does not advance.
        """
        session = self._require_session()
        request = registry.EVENT_WINDOW.build(
            buffer=str(window.buffer), older=window.older_minutes, newer=window.newer_minutes
        )
        async with session.cursor(CursorGroup.HISTORY):
            count, _ = decode_em_header(await session.expect_data(request))
            rows, skipped = await _walk(session, count) if count else ([], 0)
        events = _replayed(rows)
        if skipped or len(events) < len(rows):
            _LOGGER.warning("Event history read %d of %d events: unreadable rows skipped", len(events), count)
        return EventHistory(window=window, count=count, events=tuple(events))
