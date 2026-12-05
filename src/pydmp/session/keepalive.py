"""``KeepAlive``: ``!H`` every interval, with its ``*H`` checked (docs/protocol.md "Keep-alive ``!H``").

Only ``*H`` counts as an answer (``+H``/``-H`` are never emitted in v213, "Status tokens"). A reply that is
not ``*H``, an undecodable one, or none at all (a ``!H`` timeout leaves the session open) is a miss; a
``*H`` resets the count. ``max_misses`` consecutive misses, the panel's ``+V`` or the end of the
connection report the loss once through ``on_lost`` and end the loop.
"""

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Final, Protocol, final

from ..exceptions import DMPConnectionError, DMPInvalidResponseError, DMPTimeoutError
from ..wire import registry
from ..wire.replies import KeepAlive as KeepAliveReply
from .session import Session

_LOGGER = logging.getLogger(__name__)

MIN_INTERVAL: Final = 1.0
"""Shortest keep-alive interval in seconds."""
_KEEP_ALIVE: Final = registry.KEEP_ALIVE.build()

type LostCallback = Callable[[DMPConnectionError], Awaitable[None] | None]
"""Called once with the reason the keep-alive gave up."""


class Clock(Protocol):
    """Time source for the keep-alive and the reconnect supervisor (injectable for tests)."""

    def monotonic(self) -> float:
        """Return the current monotonic time in seconds."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Sleep for ``seconds``."""
        ...


@final
class MonotonicClock:
    """The real clock: ``time.monotonic`` and ``asyncio.sleep``."""

    def monotonic(self) -> float:
        """Return ``time.monotonic()``.

        Returns:
            Seconds on the monotonic clock.
        """
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        """Sleep with ``asyncio.sleep``.

        Args:
            seconds: How long to sleep.
        """
        await asyncio.sleep(seconds)


async def call_maybe_async[*Ts](callback: Callable[[*Ts], Awaitable[None] | None], *args: *Ts) -> None:
    """Call a sync or async user callback and await its result if it returned one.

    Args:
        callback: The callback.
        *args: Its arguments.
    """
    result = callback(*args)
    if inspect.isawaitable(result):
        await result


@final
class KeepAlive:
    """Send ``!H`` on a session every ``interval`` seconds (send to send) and watch its answers."""

    def __init__(
        self,
        session: Session,
        *,
        interval: float = 10.0,
        max_misses: int = 3,
        on_lost: LostCallback,
        clock: Clock | None = None,
    ) -> None:
        """Create a stopped keep-alive.

        Args:
            session: The logged-in session.
            interval: Seconds from one ``!H`` to the next; at least :data:`MIN_INTERVAL`.
            max_misses: Consecutive misses that count as a lost connection.
            on_lost: Called once (sync or async) with ``DMPTimeoutError`` after ``max_misses`` misses,
                ``DMPSessionExpiredError`` after the panel's ``+V``, or the ``DMPConnectionError`` that
                ended the connection; its own errors are logged, never raised.
            clock: Time source; default :class:`MonotonicClock`.
        """
        self._session = session
        self._interval = max(MIN_INTERVAL, float(interval))
        self._max_misses = max_misses
        self._on_lost = on_lost
        self._clock: Clock = clock or MonotonicClock()
        self._misses = 0
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._sleeping = False

    @property
    def misses(self) -> int:
        """Consecutive replies missed so far."""
        return self._misses

    def start(self) -> None:
        """Start the loop on the running event loop; a no-op while it runs."""
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._run(), name="pydmp-keep-alive")

    async def stop(self) -> None:
        """Stop the loop and wait for it (idempotent); from inside ``on_lost`` it only returns.

        A ``!H`` already on the wire is allowed to finish (cancelling it would close the session, since its
        late reply could not be told apart); only the sleep between keep-alives is cancelled.
        """
        task, self._task = self._task, None
        if task is None or task is asyncio.current_task():
            return
        self._stopping = True
        if self._sleeping:
            task.cancel()
        await asyncio.wait([task])

    async def _run(self) -> None:
        ended: asyncio.Future[DMPConnectionError | None] = asyncio.ensure_future(self._session.wait_closed())
        try:
            while not self._stopping:
                deadline = self._clock.monotonic() + self._interval
                error = await self._tick()
                if error is None and not self._stopping:
                    error = await self._sleep_until(deadline, ended)
                if error is not None and not self._stopping:
                    await self._lose(error)
                    return
        finally:
            ended.cancel()

    async def _tick(self) -> DMPConnectionError | None:
        try:
            reply = await self._session.request(_KEEP_ALIVE)
        except DMPTimeoutError:
            return self._miss("no reply")
        except DMPConnectionError as exc:
            return exc
        except DMPInvalidResponseError:
            return self._miss("undecodable or foreign reply")
        if isinstance(reply, KeepAliveReply):
            self._misses = 0
            return None
        return self._miss(type(reply).__name__)

    def _miss(self, kind: str) -> DMPTimeoutError | None:
        self._misses += 1
        _LOGGER.warning("Keep-alive missed (%s): %d of %d", kind, self._misses, self._max_misses)
        if self._misses < self._max_misses:
            return None
        return DMPTimeoutError(f"keep-alive: {self._max_misses} consecutive replies missed")

    async def _sleep_until(
        self, deadline: float, ended: asyncio.Future[DMPConnectionError | None]
    ) -> DMPConnectionError | None:
        """Sleep until ``deadline``, waking at once if the session ends first (returning why)."""
        sleep = asyncio.ensure_future(self._sleep(max(0.0, deadline - self._clock.monotonic())))
        self._sleeping = True
        try:
            await asyncio.wait({sleep, ended}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._sleeping = False
            sleep.cancel()
        return ended.result() if ended.done() else None

    async def _sleep(self, seconds: float) -> DMPConnectionError | None:
        await self._clock.sleep(seconds)
        return None

    async def _lose(self, error: DMPConnectionError) -> None:
        _LOGGER.warning("Keep-alive lost: %s", error)
        try:
            await call_maybe_async(self._on_lost, error)
        except Exception:  # task boundary (spec §5.4): a failing user callback is logged, never raised
            _LOGGER.exception("Keep-alive on_lost callback failed")
