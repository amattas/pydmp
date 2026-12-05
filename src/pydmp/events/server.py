"""``DMPStatusServer``: the Serial 3 (PC Log) listener (docs/protocol.md "Realtime events (Serial 3 / PC Log)").

The panel connects out and pushes one CR-terminated frame per event. Each line is checked before anything is
dispatched: a line that is not a frame gets no reply; a bad CRC is answered NAK ``STX <acct5> 0x15 CR`` and
dropped; a valid frame is answered ACK ``STX <acct5> 0x06 CR`` (the 5 account bytes echoed), and only then,
if it is a ``Z`` event, queued. One worker task parses each queued message once and calls the subscribers in
subscription order, so a slow callback never delays an ACK. The queue is bounded (oldest dropped, one WARNING
per overflow), and so are the line length, the number of connections and the time a connection may go
without a valid frame. Junk (a line that is not a frame, a bad CRC, an over-long line) and refused connections
are a WARNING at most once a minute per kind, across connections, and DEBUG otherwise: the window is time,
which no peer controls, so a host sending junk (between valid frames, or reconnecting for each line) cannot
flood the log.

Frames are not authenticated: the CRC only detects corruption. Bind the listener to the interface facing
the panel, or restrict it with firewall rules.
"""

import asyncio
import logging
import math
import threading
from datetime import UTC, datetime
from enum import Enum, auto
from typing import Final, final

from .._compat import deprecated
from ..exceptions import DMPInvalidParameterError, DMPInvalidResponseError
from ..model.types import Unsubscribe
from ..session.keepalive import call_maybe_async
from ..session.transport import log_frame
from .frame import ack_bytes, message_from_body, nak_bytes, parse_frame
from .model import EventCallback, MessageCallback, ParsedEvent, S3Message
from .parser import parse_s3_message

__all__ = ["MAX_FRAME", "DMPStatusServer"]

_LOGGER = logging.getLogger(__name__)

MAX_FRAME: Final = 1024
"""Longest line accepted without CR: ``LLL`` is at most 999 and the header 19 bytes."""
_CR: Final = b"\r"
_READ_SIZE: Final = 4096
_WARN_INTERVAL: Final = 60.0  # seconds between two WARNINGs of one kind; the others are DEBUG


def _as_message(event: ParsedEvent) -> S3Message:
    """The :class:`S3Message` an event was parsed from (``definition`` is the body's first two characters)."""
    return S3Message(
        account=event.account,
        definition=event.raw[:2],
        type_code=event.type_code,
        fields=event.fields,
        raw=event.raw,
        minutes_ago=event.minutes_ago,
    )


class _Outcome(Enum):
    """What answering one line means for its connection."""

    CLOSE = auto()
    IGNORED = auto()  # not a frame, or a bad CRC
    VALID = auto()  # a frame with a valid CRC, ACKed


@final
class DMPStatusServer:
    """Async TCP listener for Serial 3 realtime events (PC Log reports over NET).

    The default bind address ``127.0.0.1:5001`` is pydmp's choice, not the panel's; use ``"0.0.0.0"`` for a
    panel on the LAN.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 5001,
        *,
        queue_size: int = 256,
        max_connections: int = 8,
        idle_timeout: float = 300.0,
    ) -> None:
        """Create a stopped listener.

        Args:
            host: Address to bind.
            port: Port to bind; ``0`` picks a free one (read :attr:`port` after :meth:`start`).
            queue_size: Events held for dispatch (at least 1); when full the oldest is dropped.
            max_connections: Panel connections served at once (at least 1); more are closed at accept.
            idle_timeout: Seconds (above 0) a connection may go without a valid frame before it is closed.

        Raises:
            DMPInvalidParameterError: If a limit is out of range (``asyncio.Queue(0)`` would be unbounded).
        """
        if queue_size < 1 or max_connections < 1 or not idle_timeout > 0:
            raise DMPInvalidParameterError("queue_size and max_connections must be at least 1, idle_timeout above 0")
        self._host, self._port = host, port
        self._queue_size, self._max_connections, self._idle_timeout = queue_size, max_connections, idle_timeout
        self._server: asyncio.Server | None = None
        self._lifecycle = asyncio.Lock()  # start()/stop() overlap: one bind, one worker
        self._queue: asyncio.Queue[S3Message] = asyncio.Queue(queue_size)
        self._worker: asyncio.Task[None] | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._subscribers: dict[object, EventCallback] = {}
        self._legacy: dict[MessageCallback, Unsubscribe] = {}
        self._subscribe_lock = threading.Lock()
        self._last_event_at: datetime | None = None
        self._overflow_warned = False
        self._warned_at: dict[str, float] = {}  # kind -> loop time of its last WARNING

    @property
    def last_event_at(self) -> datetime | None:
        """When the last event was dispatched (UTC), or ``None``."""
        return self._last_event_at

    @property
    def port(self) -> int:
        """The bound port while started (the free port picked for ``port=0``), else the configured one."""
        if self._server is None:
            return self._port
        port: int = self._server.sockets[0].getsockname()[1]
        return port

    async def start(self) -> None:
        """Bind and start accepting panel connections (a no-op while started, or while another call starts it).

        Raises:
            OSError: If the address cannot be bound.
        """
        async with self._lifecycle:
            if self._server is not None:
                return
            self._server = await asyncio.start_server(self._handle_client, self._host, self._port)
            self._queue = asyncio.Queue(self._queue_size)
            self._worker = asyncio.create_task(self._work(self._queue), name="pydmp-s3-dispatch")
        _LOGGER.info("Serial 3 listener on %s:%d", self._host, self.port)

    async def stop(self) -> None:
        """Stop listening, close every panel connection and the worker (idempotent).

        Events still queued are dropped: they were already acknowledged, so the panel does not resend them. A
        connection accepted just before the stop is closed unanswered when its handler first runs, so nothing is
        acknowledged once the worker is gone. Connections are aborted, not flushed: a peer that does not read
        its ACKs cannot hold the stop up.
        """
        async with self._lifecycle:
            server, self._server = self._server, None
            if server is None:
                return
            server.close()
            for writer in list(self._writers):
                writer.transport.abort()
            worker, self._worker = self._worker, None
            if worker is not None:
                worker.cancel()
                await asyncio.wait([worker])
            await server.wait_closed()
        _LOGGER.info("Serial 3 listener stopped")

    def subscribe(self, callback: EventCallback) -> Unsubscribe:
        """Call ``callback`` with each dispatched event, after its frame was acknowledged.

        Callbacks run on the listener's event loop, in subscription order, one event at a time; a callback may
        be sync or async. One that raises (``CancelledError`` included) is logged with its traceback and the
        others still run. Safe to call from any thread.

        Args:
            callback: Called with each :class:`ParsedEvent`.

        Returns:
            A function that removes the callback (idempotent).
        """
        key = object()
        with self._subscribe_lock:
            self._subscribers = {**self._subscribers, key: callback}

        def unsubscribe() -> None:
            with self._subscribe_lock:
                self._subscribers = {k: v for k, v in self._subscribers.items() if k is not key}

        return unsubscribe

    @deprecated("DMPStatusServer.subscribe()")
    def register_callback(self, callback: MessageCallback) -> Unsubscribe:
        """Call ``callback`` with each dispatched message (the 1.x shape of :meth:`subscribe`).

        As in 1.x, registering a callback that is already registered changes nothing.

        Args:
            callback: Called with each :class:`S3Message`.

        Returns:
            A function that removes the callback (idempotent); the same one for a repeated registration.
        """
        if (existing := self._legacy.get(callback)) is not None:
            return existing
        remove = self.subscribe(lambda event: callback(_as_message(event)))

        def unsubscribe() -> None:
            remove()
            if self._legacy.get(callback) is unsubscribe:
                del self._legacy[callback]

        self._legacy[callback] = unsubscribe
        return unsubscribe

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._server is None:  # accepted just before stop(): the worker is gone, so nothing may be ACKed
            writer.close()
            return
        if len(self._writers) >= self._max_connections:
            self._warn("cap", "Serial 3 connection refused: %d connections open", len(self._writers))
            writer.close()
            return
        self._writers.add(writer)
        try:
            await self._serve(reader, writer)
        except OSError as exc:
            _LOGGER.debug("Serial 3 connection lost: %s", type(exc).__name__)
        finally:
            self._writers.discard(writer)
            writer.close()

    def _warn(self, kind: str, message: str, *args: object) -> None:
        """Log ``message`` at WARNING if ``kind`` had none for :data:`_WARN_INTERVAL` seconds, else at DEBUG."""
        now = asyncio.get_running_loop().time()
        due = now - self._warned_at.get(kind, -math.inf) >= _WARN_INTERVAL
        if due:
            self._warned_at[kind] = now
        _LOGGER.log(logging.WARNING if due else logging.DEBUG, message, *args)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Read CR-terminated lines until the panel closes, a line runs too long or no valid frame comes in time.

        Only a frame with a valid CRC pushes the idle deadline back: empty lines, lines that are not frames and
        bad CRCs do not, so a host trickling junk cannot hold a connection slot.
        """
        buffer = b""
        idle = asyncio.timeout(self._idle_timeout)
        try:
            async with idle:
                while chunk := await reader.read(_READ_SIZE):
                    *lines, buffer = (buffer + chunk).split(_CR)
                    if max(map(len, (*lines, buffer))) > MAX_FRAME:  # a complete line too: one read is 4096
                        self._warn("over-long", "Serial 3 line over %d bytes: closing the connection", MAX_FRAME)
                        return
                    for line in lines:
                        outcome = await self._answer(line, writer) if line else _Outcome.IGNORED
                        if outcome is _Outcome.CLOSE:
                            return
                        if outcome is _Outcome.VALID:
                            idle.reschedule(asyncio.get_running_loop().time() + self._idle_timeout)
        except TimeoutError:
            _LOGGER.debug("Serial 3 connection without a valid frame for %s s: closing it", self._idle_timeout)

    async def _answer(self, line: bytes, writer: asyncio.StreamWriter) -> _Outcome:
        """Reply to one line and queue its event.

        A line that is not a frame and a bad CRC are WARNINGs at most once a minute each (see :meth:`_warn`).
        """
        log_frame("<<< s3", line, sensitive=False)
        try:
            frame = parse_frame(line)
        except DMPInvalidResponseError:
            self._warn("not-a-frame", "Serial 3: ignoring a line that is not a frame (%d bytes)", len(line))
            return _Outcome.IGNORED
        reply = ack_bytes(frame) if frame.crc_valid else nak_bytes(frame)
        try:
            writer.write(reply)
            await writer.drain()
        except OSError as exc:
            _LOGGER.debug("Serial 3 reply failed (%s): closing the connection", type(exc).__name__)
            return _Outcome.CLOSE
        log_frame(">>> s3", reply, sensitive=False)
        if not frame.crc_valid:
            self._warn("bad-crc", "Serial 3: CRC mismatch, frame NAKed and not dispatched (%d bytes)", len(line))
            return _Outcome.IGNORED
        if frame.minutes_ago is None or not frame.body.startswith("Z"):
            _LOGGER.debug("Serial 3: not a Z event, not dispatched")
            return _Outcome.VALID
        if frame.length is not None and frame.length != len(frame.body) + len(_CR):
            _LOGGER.debug("Serial 3: length field %03d, body %d bytes [bench]", frame.length, len(frame.body))
        self._enqueue(message_from_body(frame.account_field.decode("ascii"), frame.body, minutes_ago=frame.minutes_ago))
        return _Outcome.VALID

    def _enqueue(self, message: S3Message) -> None:
        if self._queue.full():
            self._queue.get_nowait()
            if not self._overflow_warned:
                self._overflow_warned = True
                _LOGGER.warning("Serial 3 dispatch queue full (%d): dropping the oldest events", self._queue_size)
        self._queue.put_nowait(message)

    async def _work(self, queue: asyncio.Queue[S3Message]) -> None:
        while True:
            message = await queue.get()
            self._overflow_warned = self._overflow_warned and not queue.empty()
            await self._dispatch(parse_s3_message(message))

    async def _dispatch(self, event: ParsedEvent) -> None:
        self._last_event_at = datetime.now(UTC)
        task = asyncio.current_task()
        for callback in self._subscribers.values():  # a snapshot: subscribe() rebinds, never mutates
            try:
                await call_maybe_async(callback, event)
            except asyncio.CancelledError:
                # The callback's own CancelledError (it awaited something another task cancelled) is its failure:
                # the worker must survive it, or every later, already-ACKed event would be lost.
                if task is None or not task.cancelling():
                    _LOGGER.exception("Serial 3 subscriber failed")
            except Exception:  # task boundary (spec §5.4): a failing subscriber is logged, the others still run
                _LOGGER.exception("Serial 3 subscriber failed")
            if task is not None and task.cancelling():
                raise asyncio.CancelledError  # stop() cancelled the worker, even if a callback swallowed it
