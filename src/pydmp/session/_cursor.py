"""Cursor groups for ``Session`` (docs/protocol.md "Session": ``?WA``, ``?WB`` and ``?WX`` share cursor state).

A scan holds its group from its first page to its last, so no other scan of the group runs in between;
commands without a cursor (keep-alive, control) still share the wire between pages.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager

from ..wire.spec import CommandSpec, CursorGroup


class CursorLocks:
    """``cursor()`` and the cursor check of ``Session.request`` (mixed into ``Session``)."""

    def __init__(self) -> None:
        """Create one free lock per cursor group."""
        self._cursor_locks = {group: asyncio.Lock() for group in CursorGroup}
        self._cursor_owners: dict[CursorGroup, asyncio.Task[object] | None] = dict.fromkeys(CursorGroup)

    def cursor(self, group: CursorGroup) -> AbstractAsyncContextManager[None]:
        """Hold a cursor group for a whole scan (docs/protocol.md "Session": ``?WA``/``?WB``/``?WX`` share it).

        Only the task that entered the context may send the group's commands; other tasks wait for the
        group, while commands without a cursor (keep-alive, control) still share the wire between pages.

        Args:
            group: The cursor group.

        Returns:
            An async context manager holding the group's lock.
        """
        return self._hold(group)

    @contextlib.asynccontextmanager
    async def _hold(self, group: CursorGroup) -> AsyncIterator[None]:
        async with self._cursor_locks[group]:
            self._cursor_owners[group] = asyncio.current_task()
            try:
                yield
            finally:
                self._cursor_owners[group] = None

    def _require_cursor(self, spec: CommandSpec) -> None:
        """Refuse a command of a cursor group the current task does not hold.

        Raises:
            RuntimeError: If ``spec`` has a cursor group the current task does not hold (programming error).
        """
        if spec.cursor is not None and self._cursor_owners[spec.cursor] is not asyncio.current_task():
            raise RuntimeError(f"{spec.name}: send it inside session.cursor({spec.cursor.name})")
