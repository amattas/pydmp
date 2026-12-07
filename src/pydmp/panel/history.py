"""Event history: the ``?EM`` window and its ``?EI`` pages (docs/protocol.md "Get time / event history")."""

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
from ..wire import registry
from ..wire.pages.history import decode_history_page
from ..wire.pages.system import decode_em_header
from ..wire.spec import CursorGroup
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

_FIRST_INDEX: Final = 0
"""**[bench]** (open item 6): the ``?EI`` index of a window's first row ("``?EI<NNNNN>`` from ``00000``"), so a
window of ``count`` rows ends at index ``count - 1``."""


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


class HistoryMixin(_PanelCore):
    """``get_event_history()`` (normal tier)."""

    async def get_event_history(self, window: HistoryWindow) -> EventHistory:
        """Read the events of a window: ``?EM<m><UUUUU><LLLLL>``, then ``?EI<NNNNN>`` pages on the same session.

        The window and every page run under one hold of the history cursor, so a clock read (also ``?EM``,
        which replaces the window) never lands between pages. One round trip per page; narrow the window to
        bound the walk. Unreadable rows are skipped with one count-only WARNING.

        Args:
            window: The window: bounds in minutes ago (0-65535) and the buffer.

        Returns:
            The panel's count and the events read, each ``is_replay=True``; never pass them to ``apply_event``.

        Raises:
            DMPInvalidParameterError: If a bound is not an ``int`` 0-65535 (nothing is sent).
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPCommandNAKError: If the panel refuses a page.
            DMPConnectionError: If not connected, or the connection fails.
            DMPSessionExpiredError: If the session expires during the walk (the window is gone with it).
            DMPInvalidResponseError: If a reply is malformed, answers another command or does not advance.
        """
        session = self._require_session()
        request = registry.EVENT_WINDOW.build(
            buffer=window.buffer.value, older=window.older_minutes, newer=window.newer_minutes
        )
        rows: list[str] = []
        skipped = 0
        async with session.cursor(CursorGroup.HISTORY):
            count, _ = decode_em_header(await session.expect_data(request))
            if count:
                last = _FIRST_INDEX + count - 1
                pages = iter_numbered_rows(
                    session, registry.EVENT_ROWS, _FIRST_INDEX, limit=last, decode=decode_history_page, held=True
                )
                async for page in pages:
                    rows.extend(page.records)
                    skipped += page.skipped
        events = _replayed(rows)
        if skipped or len(events) < len(rows):
            _LOGGER.warning("Event history read %d of %d events: unreadable rows skipped", len(events), count)
        return EventHistory(window=window, count=count, events=tuple(events))
