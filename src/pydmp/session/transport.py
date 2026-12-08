"""Frame-accurate asyncio TCP transport (docs/protocol.md "Framing").

``Transport.send`` paces and writes one request frame; ``Transport.read_frame`` returns the next reply
frame (read to CR, optional NUL skipped, STX resync). The session serialises sends (one request on the wire
until its reply is routed) and runs the only reader. Pacing and the connection are injectable. Every
send or read failure closes the socket before it is raised.
"""

import asyncio
import contextlib
import logging
import re
from collections import deque
from collections.abc import Awaitable
from typing import Final, Protocol, Self, final

from ..exceptions import DMPConnectionError, DMPInvalidResponseError, DMPTimeoutError
from ..wire.framing import FrameReader
from ..wire.redact import redact

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORT: Final = 2011
"""The panel's integrator listener port."""
RATE_LIMIT_SECONDS: Final = 0.3
"""Default send-to-send spacing (``IntervalPacer``)."""

_READ_SIZE: Final = 4096
# An optional "@ AAAAA" (reply) or "@AAAAA" (request) header, then a class character and up to two root
# characters: a letter, then a letter or "=" (no digit, which would be the argument's first digit, as in
# ?U005); "V2" is the one root ending in a digit. Matched on the redacted text, so a secret marker keeps its
# root and loses its payload.
_ROOT: Final = re.compile(r"(?:@ ?[ 0-9]{5})?([!?*+=-](?:V2|[A-Za-z][A-Za-z=]?)?)")
_NO_ROOT: Final = "<no root>"

__all__ = [
    "DEFAULT_PORT",
    "RATE_LIMIT_SECONDS",
    "ConnectionFactory",
    "IntervalPacer",
    "Pacer",
    "Transport",
    "log_frame",
]


def _root(frame: bytes) -> str:
    """The command root of a whole frame (e.g. ``*P=``), or ``<no root>``; no other frame text is shown."""
    match = _ROOT.match(redact(frame))
    return match.group(1) if match else _NO_ROOT


def log_frame(direction: str, frame: bytes, *, sensitive: bool, nul: bool | None = None) -> None:
    """Log one whole frame at DEBUG: the only frame logger in pydmp.

    Args:
        direction: ``">>>"`` (request), ``"<<<"`` (reply or unsolicited ``+V``) or ``"<<< dropped"`` (a
            frame no request owns).
        frame: The whole frame, never a raw socket chunk (a secret split across reads could not be redacted).
        sensitive: The frame belongs to a secret-bearing command or a ``@sensitive`` call, or is a
            dropped frame: only its root and length are logged, e.g. ``>>> ?P= [14 bytes, sensitive]``
            (``<no root>`` when the frame does not start with one). Otherwise the frame is logged
            through :func:`~pydmp.wire.redact.redact`.
        nul: Whether a NUL (the optional trailing NUL after CR, open item 1 **[bench]**) was skipped in
            the read that completed this reply; ``None`` for requests.
    """
    if not _LOGGER.isEnabledFor(logging.DEBUG):
        return
    shown = f"{_root(frame)} [{len(frame)} bytes, sensitive]" if sensitive else repr(redact(frame))
    if nul is None:
        _LOGGER.debug("%s %s", direction, shown)
    else:
        _LOGGER.debug("%s %s (nul=%s)", direction, shown, nul)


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


class ConnectionFactory(Protocol):
    """Opens the TCP stream to ``host:port``; ``asyncio.open_connection`` by default."""

    def __call__(self, host: str, port: int) -> Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
        """Return an awaitable of the ``(reader, writer)`` pair for ``host:port``."""
        ...


@final
class Transport:
    """One TCP connection to a panel.

    Attributes:
        host: Panel host.
        port: Panel port.
        timeout: Seconds to wait for a connection (the session also uses it as its reply timeout).
        last_nul: Whether a NUL was skipped in the read that completed the last frame (logged by the
            session with that frame).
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
            timeout: Seconds to wait for a connection (and the session's reply timeout).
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
        self._queued: deque[bytes] = deque()
        self.last_nul = False

    @property
    def is_connected(self) -> bool:
        """Whether the socket is open (it closes itself on any send or read failure)."""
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
        self._queued.clear()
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

    async def pace(self) -> None:
        """Wait for the pacer's next send turn (call once before each :meth:`send`)."""
        await self._pacer.wait_turn()

    async def send(self, frame: bytes) -> None:
        """Write one request frame (the caller waited for :meth:`pace` first).

        The caller serialises requests: the next frame goes on the wire only after the reply to the
        previous one was read (docs/protocol.md "Framing": never pipeline).

        Args:
            frame: One encoded request (``pydmp.wire.framing.encode_request``).

        Raises:
            DMPConnectionError: If not connected or the write fails (the socket is closed first).
        """
        writer = self._writer
        if writer is None:
            raise DMPConnectionError("Not connected to panel")
        try:
            writer.write(frame)
            await writer.drain()
        except OSError as exc:
            self._close(writer)
            raise DMPConnectionError(f"Connection to panel failed: {exc}") from exc
        except BaseException:
            # Cancelled mid-write: the frame may be partly on the wire, so the connection cannot be reused.
            self._close(writer)
            raise

    async def read_frame(self) -> bytes:
        """Return the next reply frame, waiting as long as it takes.

        Frames completed by one read are returned one per call, in order, before the socket is read again.
        Only the session's reader task calls this (one reader per stream).

        Returns:
            The frame between STX and CR, e.g. ``b"@     1*H"``.

        Raises:
            DMPConnectionError: If not connected, the panel closed the socket or the socket failed.
            DMPInvalidResponseError: If a frame is longer than ``MAX_FRAME_BYTES``.
        """
        while not self._queued:
            reader, writer = self._reader, self._writer
            if reader is None or writer is None:
                raise DMPConnectionError("Not connected to panel")
            try:
                chunk = await reader.read(_READ_SIZE)
            except OSError as exc:
                self._close(writer)
                raise DMPConnectionError(f"Connection to panel failed: {exc}") from exc
            if not chunk:
                self._close(writer)
                raise DMPConnectionError("Panel closed the connection")
            nuls = self._frames.nuls_skipped
            try:
                self._queued.extend(self._frames.feed(chunk))
            except DMPInvalidResponseError:
                self._close(writer)
                raise
            self.last_nul = self._frames.nuls_skipped > nuls
        return self._queued.popleft()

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

    def _close(self, writer: asyncio.StreamWriter) -> None:
        """Close ``writer`` and forget its state if it is still the current connection."""
        writer.close()
        if self._writer is writer:
            self._reader = self._writer = None
            self._frames = FrameReader()
            self._queued.clear()
