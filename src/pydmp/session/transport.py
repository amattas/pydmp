"""Frame-accurate asyncio TCP transport (docs/protocol.md "Framing").

``Transport.exchange`` puts exactly one request on the wire under the wire lock, waits for one reply
frame (read to CR, optional NUL skipped, STX resync) and releases the lock. Pacing and the connection
are injectable. Every failure closes the socket before it is raised.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable
from typing import Final, Protocol, Self, final

from ..const.protocol import DEFAULT_PORT, RATE_LIMIT_SECONDS
from ..exceptions import DMPConnectionError, DMPTimeoutError
from ..wire.framing import FrameReader
from ..wire.redact import redact

_LOGGER = logging.getLogger(__name__)
_READ_SIZE: Final = 4096
# Header lengths: reply "@ SP AAAAA", request "@AAAAA". PR 5's wire.framing.strip_account replaces these.
_REPLY_HEADER_LEN: Final = 7
_REQUEST_HEADER_LEN: Final = 6

__all__ = [
    "DEFAULT_PORT",
    "RATE_LIMIT_SECONDS",
    "ConnectionFactory",
    "IntervalPacer",
    "Pacer",
    "Transport",
    "log_frame",
]


def log_frame(direction: str, frame: bytes, *, sensitive: bool, nul: bool | None = None) -> None:
    """Log one whole frame at DEBUG, redacted: the only frame logger in pydmp.

    Args:
        direction: ``">>>"`` (request), ``"<<<"`` (reply) or ``"<<< dropped"`` (a frame no request owns).
        frame: The whole frame, never a raw socket chunk (a secret split across reads could not be redacted).
        sensitive: The command's request or reply may carry a secret; a frame without a redaction marker is
            then logged by length only.
        nul: Whether a NUL preceded the reply (bench evidence for the optional trailing NUL); ``None`` for
            requests.
    """
    if not _LOGGER.isEnabledFor(logging.DEBUG):
        return
    text = redact(frame)
    if sensitive and "<redacted>" not in text:
        text = f"<{len(frame)} bytes>"
    if nul is None:
        _LOGGER.debug("%s %r", direction, text)
    else:
        _LOGGER.debug("%s %r (nul=%s)", direction, text, nul)


class Pacer(Protocol):
    """Decides when the next request may go on the wire."""

    async def wait_turn(self) -> None:
        """Wait until the next request may be sent; called inside the wire lock, before each send."""


@final
class IntervalPacer:
    """Keep at least ``interval`` seconds between the starts of consecutive sends."""

    def __init__(self, interval: float) -> None:
        """Create a pacer.

        Args:
            interval: Minimum send-to-send spacing in seconds; ``0`` disables pacing.
        """
        self._interval = interval
        self._last: float | None = None

    async def wait_turn(self) -> None:
        """Sleep until ``interval`` has passed since the previous turn."""
        loop = asyncio.get_running_loop()
        if self._last is not None:
            delay = self._last + self._interval - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
        self._last = loop.time()


def _is_session_closed(request: bytes, frame: bytes) -> bool:
    """Whether ``frame`` is a bare ``+V`` answering a request other than ``!V0``.

    Framing/Session: the session is not logged in, either because the panel ended it (idle expiry, open
    item 2 [bench]) or because the request preceded login on a listener that requires it (open item 1
    [bench]).
    """
    root = request[_REQUEST_HEADER_LEN : _REQUEST_HEADER_LEN + 3]
    return frame[_REPLY_HEADER_LEN:] == b"+V" and root != b"!V0"


class ConnectionFactory(Protocol):
    """Opens the TCP stream to ``host:port``; ``asyncio.open_connection`` by default."""

    def __call__(self, host: str, port: int) -> Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
        """Return an awaitable of the ``(reader, writer)`` pair for ``host:port``."""
        ...


@final
class Transport:
    """One TCP connection to a panel, carrying one request at a time.

    Attributes:
        host: Panel host.
        port: Panel port.
        timeout: Default seconds to wait for a connection or a reply.
        last_nul: Whether a NUL was skipped in the read that completed the last reply (logged by the
            session with that reply).
    """

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        timeout: float = 10.0,
        *,
        pacer: Pacer | None = None,
        connection_factory: ConnectionFactory | None = None,
    ) -> None:
        """Create a disconnected transport.

        Args:
            host: Panel host.
            port: Panel port.
            timeout: Default seconds to wait for a connection or a reply.
            pacer: Send pacing; default ``IntervalPacer(RATE_LIMIT_SECONDS)`` (0.3 s), read when the
                transport is built.
            connection_factory: Opens the stream; default ``asyncio.open_connection``.
        """
        self.host = host
        self.port = port
        self.timeout = timeout
        self._pacer: Pacer = pacer if pacer is not None else IntervalPacer(RATE_LIMIT_SECONDS)
        self._open: ConnectionFactory = connection_factory or asyncio.open_connection
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._frames = FrameReader()
        self._wire_lock = asyncio.Lock()
        self.last_nul = False

    @property
    def is_connected(self) -> bool:
        """Whether the socket is open (it closes itself on any exchange failure)."""
        return self._writer is not None and not self._writer.is_closing()

    async def connect(self) -> None:
        """Open the connection; a no-op when already connected.

        Raises:
            DMPTimeoutError: If the connection is not established within ``timeout``.
            DMPConnectionError: If the connection fails.
        """
        if self.is_connected:
            return
        try:
            reader, writer = await asyncio.wait_for(self._open(self.host, self.port), self.timeout)
        except TimeoutError as exc:
            raise DMPTimeoutError(f"Connection timeout to {self.host}:{self.port}") from exc
        except OSError as exc:
            raise DMPConnectionError(f"Failed to connect to {self.host}:{self.port}: {exc}") from exc
        self._reader, self._writer = reader, writer
        self._frames = FrameReader()
        _LOGGER.info("Transport connected to %s:%s", self.host, self.port)

    async def disconnect(self) -> None:
        """Close the connection; a no-op when not connected."""
        writer = self._writer
        if writer is None:
            return
        self._close(writer)
        with contextlib.suppress(OSError):
            await writer.wait_closed()
        _LOGGER.info("Transport disconnected")

    async def exchange(self, request: bytes, *, timeout: float | None = None) -> bytes:  # noqa: ASYNC109 - per-call reply timeout
        """Send one request frame and return the next reply frame.

        Holds the wire lock from pacing to the reply, so concurrent callers never pipeline. The reply
        is the first frame read after the send; its content is the caller's to interpret. A bare ``+V``
        answers only ``!V0``; to any other request it means the session is not logged in: either the
        panel ended it (idle expiry, open item 2 **[bench]**) or the request preceded login on a listener
        that requires it (open item 1 **[bench]**). The real reply may then still be queued, so the
        transport closes itself before returning that ``+V``. Further complete frames that arrive in the
        same read are logged and discarded. A frame still incomplete when the reply is returned, or one
        that arrives in a later read, is returned by the next exchange; other unsolicited frames are
        the session's job.

        Args:
            request: One encoded request (``pydmp.wire.framing.encode_request``).
            timeout: Seconds to wait for the reply; default ``self.timeout``.

        Returns:
            The frame between STX and CR, e.g. ``b"@     1*H"``.

        Raises:
            DMPConnectionError: If not connected, the panel closed the socket or the socket failed.
            DMPTimeoutError: If no complete frame arrives within the timeout.
            DMPInvalidResponseError: If a reply frame is longer than ``MAX_FRAME_BYTES``.
        """
        async with self._wire_lock:
            reader, writer = self._reader, self._writer
            if reader is None or writer is None:
                raise DMPConnectionError("Not connected to panel")
            await self._pacer.wait_turn()
            try:
                return await asyncio.wait_for(
                    self._round_trip(reader, writer, request), self.timeout if timeout is None else timeout
                )
            except TimeoutError as exc:
                self._close(writer)
                raise DMPTimeoutError("No reply from panel within the timeout") from exc
            except OSError as exc:
                self._close(writer)
                raise DMPConnectionError(f"Connection to panel failed: {exc}") from exc
            except BaseException:
                self._close(writer)
                raise

    async def send_and_receive(self, data: bytes) -> bytes:
        """Return ``STX + exchange(data) + CR`` for the 1.x decoder (removed later in 2.0).

        Args:
            data: One encoded request.

        Returns:
            The reply frame with its STX and CR restored (the optional NUL is dropped).

        Raises:
            DMPConnectionError: As for :meth:`exchange` (not connected, socket closed or failed), or
                when a request other than ``!V0`` is answered by a bare ``+V`` (session not logged in:
                idle expiry or pre-login; the transport has closed itself).
            DMPTimeoutError: If no reply frame arrives within the timeout.
            DMPInvalidResponseError: If a reply frame is longer than ``MAX_FRAME_BYTES``.
        """
        frame = await self.exchange(data)
        if _is_session_closed(data, frame):
            raise DMPConnectionError("Panel session not logged in (bare +V: idle expiry or pre-login)")
        return b"\x02" + frame + b"\r"

    async def __aenter__(self) -> Self:
        """Connect.

        Returns:
            The connected transport.

        Raises:
            DMPConnectionError: As for :meth:`connect`.
        """
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        """Disconnect."""
        await self.disconnect()

    async def _round_trip(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, request: bytes) -> bytes:
        writer.write(request)
        await writer.drain()
        frames: list[bytes] = []
        while not frames:
            chunk = await reader.read(_READ_SIZE)
            if not chunk:
                raise DMPConnectionError("Panel closed the connection")
            nuls = self._frames.nuls_skipped
            frames = self._frames.feed(chunk)
        self.last_nul = self._frames.nuls_skipped > nuls
        for stale in frames[1:]:
            log_frame("<<< dropped", stale, sensitive=False)
        if _is_session_closed(request, frames[0]):
            # The real reply may still be queued behind the +V: close so it can never answer the next request.
            self._close(writer)
        return frames[0]

    def _close(self, writer: asyncio.StreamWriter) -> None:
        """Close ``writer`` and forget its state if it is still the current connection."""
        writer.close()
        if self._writer is writer:
            self._reader = self._writer = None
            self._frames = FrameReader()
