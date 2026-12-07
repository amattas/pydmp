"""The session's single reader: one task reads every frame and routes it (docs/protocol.md "Framing", "Session").

A frame answers the pending request if it can (``*H`` only a keep-alive); a ``+V`` nothing pending expects ends
the session (``EXPIRED``); other unsolicited frames are dropped and logged by kind and length only. Each timed-out
keep-alive leaves one late reply owed: the next frames pay that debt, oldest first, before any request can take one.
"""

import asyncio
import logging
from enum import Enum, auto
from typing import final

from ..exceptions import DMPConnectionError, DMPError, DMPInvalidResponseError, DMPSessionExpiredError
from ..wire.replies import KeepAlive, Reply, SessionClosed, decode_reply
from ..wire.spec import CommandSpec
from .transport import Transport, log_frame

_LOGGER = logging.getLogger(__name__)


class SessionState(Enum):
    """Where a session stands: ``EXPIRED`` (the panel sent ``+V``) and ``CLOSED`` are final."""

    OPEN = auto()
    LOGGED_IN = auto()
    EXPIRED = auto()
    CLOSED = auto()


@final
class Pump:
    """The reader task of one open connection, its pending-request slot and its end signal."""

    def __init__(self, transport: Transport) -> None:
        """Start reading ``transport``, which nothing else may read (call from a running event loop)."""
        loop = asyncio.get_running_loop()
        self.state = SessionState.OPEN
        self._transport = transport
        self._pending: tuple[CommandSpec, asyncio.Future[Reply]] | None = None
        self._ended: asyncio.Future[DMPConnectionError] = loop.create_future()
        self._dropped = 0
        self._debt = 0
        self._paid: asyncio.Future[None] | None = None
        self._task = loop.create_task(self._run(), name="pydmp-session-reader")
        self._task.add_done_callback(self._reader_done)

    def expect(self, spec: CommandSpec) -> asyncio.Future[Reply]:
        """Open the pending slot for ``spec``'s request just before it is sent; return its reply future."""
        future: asyncio.Future[Reply] = asyncio.get_running_loop().create_future()
        self._pending = (spec, future)
        return future

    def owe(self, future: asyncio.Future[Reply]) -> None:
        """Close the slot of ``future``, a timed-out keep-alive, and count the late reply it still owes.

        If the reader already took a frame into that slot (it came in the same loop turn as the timeout), the
        keep-alive's reply is spent and nothing is owed.
        """
        if self._pending is not None and self._pending[1] is future:
            self._pending = None
            self._debt += 1

    @property
    def owed(self) -> bool:
        """Whether timed-out keep-alives still owe late replies (the next frames pay them first)."""
        return self._debt > 0

    def paid(self) -> asyncio.Future[None]:
        """A future done once every owed late reply has come, or the session ends (call while ``owed``)."""
        if self._paid is None or self._paid.done():
            self._paid = asyncio.get_running_loop().create_future()
        return self._paid

    def mark(self, state: SessionState) -> None:
        """Record a login (``LOGGED_IN``) or logout (``OPEN``); an ended session stays ended."""
        if self.state in {SessionState.OPEN, SessionState.LOGGED_IN}:
            self.state = state

    async def wait_ended(self) -> DMPConnectionError:
        """Wait until the session ends; return ``DMPSessionExpiredError`` for a ``+V``, else a connection error."""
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
            reply: Reply | DMPError = decode_reply(frame)
        except DMPInvalidResponseError as exc:
            reply = exc
        if isinstance(reply, SessionClosed) and (pending is None or SessionClosed not in pending[0].expects):
            log_frame("<<<", frame, sensitive=False, nul=self._transport.last_nul)
            self._end(SessionState.EXPIRED, DMPSessionExpiredError("the panel ended the session (+V)"))
        elif self._debt:
            self._pay(frame)
        elif pending is None or (isinstance(reply, KeepAlive) and KeepAlive not in pending[0].expects):
            self._drop("undecodable" if isinstance(reply, DMPError) else type(reply).__name__, frame)
        else:
            (spec, future), self._pending = pending, None
            log_frame("<<<", frame, sensitive=spec.sensitive, nul=self._transport.last_nul)
            if not future.done():
                future.set_exception(reply) if isinstance(reply, DMPError) else future.set_result(reply)

    def _pay(self, frame: bytes) -> None:
        """Take ``frame`` as the oldest owed late keep-alive reply (any kind: a miss is the keep-alive's to count)."""
        self._debt -= 1
        _LOGGER.debug("Late keep-alive reply taken (%d bytes, %d still owed)", len(frame), self._debt)
        log_frame("<<< late", frame, sensitive=True, nul=self._transport.last_nul)
        if not self._debt and self._paid is not None and not self._paid.done():
            self._paid.set_result(None)

    def _drop(self, kind: str, frame: bytes) -> None:
        # Kind and length only (a late *P= must not leak); the peer sets the count: WARNING on drop 1, 2, 4, 8...
        self._dropped += 1
        level = logging.DEBUG if self._dropped & (self._dropped - 1) else logging.WARNING
        _LOGGER.log(level, "Dropped an unsolicited %s frame (%d bytes, %d so far)", kind, len(frame), self._dropped)
        log_frame("<<< dropped", frame, sensitive=True, nul=self._transport.last_nul)

    def _end(self, state: SessionState, error: DMPConnectionError, cause: DMPError | None = None) -> None:
        """Move to ``state`` (``EXPIRED`` or ``CLOSED``) and fail the pending request; the first end wins."""
        if self.state is SessionState.CLOSED:
            return
        self.state = state
        if not self._ended.done():
            self._ended.set_result(error)
        pending, self._pending = self._pending, None
        if pending is not None and not pending[1].done():
            pending[1].set_exception(cause or error)
        if self._paid is not None and not self._paid.done():
            self._paid.set_result(None)  # whoever waits for the debt sees the end next

    def _reader_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (exc := task.exception()) is not None:
            self._end(SessionState.CLOSED, DMPConnectionError(f"Session reader failed: {exc!r}"))
