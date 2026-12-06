"""The session's single reader: one task reads every frame and routes it (docs/protocol.md "Framing", "Session").

A frame answers the pending request when one is waiting and the frame can answer it; anything else is
unsolicited. A ``*H`` answers only a keep-alive (a late ``*H`` to an earlier timed-out ``!H`` is never
another request's reply). A ``+V`` that the pending request does not expect (everything but ``!V0``), or
that arrives with nothing pending, means the panel ended the session: the state moves to ``EXPIRED`` and
:meth:`Pump.wait_ended` resolves at once. Other unsolicited frames are dropped and logged by kind and length.
"""

import asyncio
import logging
from enum import Enum, auto
from typing import NamedTuple, final

from ..exceptions import DMPConnectionError, DMPError, DMPInvalidResponseError, DMPSessionExpiredError
from ..wire.replies import KeepAlive, Reply, SessionClosed, decode_reply
from ..wire.spec import CommandSpec
from .transport import Transport, log_frame

_LOGGER = logging.getLogger(__name__)


class _Pending(NamedTuple):
    """The request waiting for its reply: what may answer it, where the reply goes, and how to log it."""

    spec: CommandSpec
    future: asyncio.Future[Reply]
    sensitive: bool


class SessionState(Enum):
    """Where a session stands."""

    OPEN = auto()
    """Socket open, not logged in."""
    LOGGED_IN = auto()
    """The panel accepted ``!V2``."""
    EXPIRED = auto()
    """The panel answered or sent ``+V``: nothing more is sent on this socket."""
    CLOSED = auto()
    """The socket is closed."""


@final
class Pump:
    """The reader task of one open connection, its pending-request slot and its end signal."""

    def __init__(self, transport: Transport) -> None:
        """Start reading ``transport`` (call from a running event loop).

        Args:
            transport: The connected transport; nothing else may read it.
        """
        loop = asyncio.get_running_loop()
        self.state = SessionState.OPEN
        self._transport = transport
        self._pending: _Pending | None = None
        self._ended: asyncio.Future[DMPConnectionError] = loop.create_future()
        self._task = loop.create_task(self._run(), name="pydmp-session-reader")
        self._task.add_done_callback(self._reader_done)

    def expect(self, spec: CommandSpec, *, sensitive: bool) -> asyncio.Future[Reply]:
        """Open the pending slot for a request built from ``spec``, just before it is sent.

        Args:
            spec: The request's spec (what may answer it).
            sensitive: Log the reply by root and length only (decided in the sending task, whose
                ``@sensitive`` scope this reader task cannot see).

        Returns:
            The future the reply (or the session's end) is delivered to.
        """
        future: asyncio.Future[Reply] = asyncio.get_running_loop().create_future()
        self._pending = _Pending(spec, future, sensitive)
        return future

    def mark(self, state: SessionState) -> None:
        """Record a login (``LOGGED_IN``) or logout (``OPEN``); an ended session stays ended."""
        if self.state in {SessionState.OPEN, SessionState.LOGGED_IN}:
            self.state = state

    def forget(self, future: asyncio.Future[Reply]) -> None:
        """Close the pending slot if it still holds ``future`` (a later frame is then unsolicited)."""
        if self._pending is not None and self._pending.future is future:
            self._pending = None

    async def wait_ended(self) -> DMPConnectionError:
        """Wait until the session ends (expiry, EOF, socket error or close).

        Returns:
            Why it ended: ``DMPSessionExpiredError`` for a ``+V``, another ``DMPConnectionError`` otherwise.
        """
        return await asyncio.shield(self._ended)

    async def stop(self) -> None:
        """End the session as closed and wait for the reader task to finish."""
        self._end(SessionState.CLOSED, DMPConnectionError("Session closed"))
        self._task.cancel()
        await asyncio.wait([self._task])

    async def _run(self) -> None:
        while True:
            try:
                frame = await self._transport.read_frame()
            except DMPConnectionError as exc:
                self._end(SessionState.CLOSED, exc)
                return
            except DMPInvalidResponseError as exc:  # an oversize frame: the transport closed the socket
                self._end(SessionState.CLOSED, DMPConnectionError(f"Connection to panel failed: {exc}"), exc)
                return
            self._route(frame)

    def _route(self, frame: bytes) -> None:
        pending = self._pending
        try:
            reply = decode_reply(frame)
        except DMPInvalidResponseError as exc:
            if pending is None:
                self._drop("undecodable", frame)
            else:
                self._deliver(pending, frame, exc)
            return
        if isinstance(reply, SessionClosed) and (pending is None or SessionClosed not in pending.spec.expects):
            log_frame("<<<", frame, sensitive=False, nul=self._transport.last_nul)
            self._end(SessionState.EXPIRED, DMPSessionExpiredError("the panel ended the session (+V)"))
        elif pending is None or (isinstance(reply, KeepAlive) and KeepAlive not in pending.spec.expects):
            self._drop(type(reply).__name__, frame)
        else:
            self._deliver(pending, frame, reply)

    def _deliver(self, pending: _Pending, frame: bytes, outcome: Reply | DMPError) -> None:
        future = pending.future
        log_frame("<<<", frame, sensitive=pending.sensitive, nul=self._transport.last_nul)
        self._pending = None
        if future.done():
            return
        if isinstance(outcome, DMPError):
            future.set_exception(outcome)
        else:
            future.set_result(outcome)

    def _drop(self, kind: str, frame: bytes) -> None:
        # No request owns the frame, so its sensitivity is unknown: kind and length only (a late *P= must not leak).
        _LOGGER.warning("Dropped an unsolicited %s frame (%d bytes)", kind, len(frame))
        log_frame("<<< dropped", frame, sensitive=True, nul=self._transport.last_nul)

    def _end(self, state: SessionState, error: DMPConnectionError, cause: DMPError | None = None) -> None:
        """Move to ``state`` (``EXPIRED`` or ``CLOSED``) and fail the pending request; the first end wins."""
        if self.state is SessionState.CLOSED:
            return
        self.state = state
        if not self._ended.done():
            self._ended.set_result(error)
        pending, self._pending = self._pending, None
        if pending is not None and not pending.future.done():
            pending.future.set_exception(cause or error)

    def _reader_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (exc := task.exception()) is not None:
            # The type only: an unexpected error may quote the frame it failed on, and frames carry secrets.
            self._end(SessionState.CLOSED, DMPConnectionError(f"Session reader failed: {type(exc).__name__}"))
