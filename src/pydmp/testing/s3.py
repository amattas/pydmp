r"""Serial 3 (PC Log) frames and a loopback client, for tests of a ``DMPStatusServer`` (public).

Frames follow docs/protocol.md "Realtime events (Serial 3 / PC Log)":
``STX <CRC4> SP SP <acct5> SP &<min5> Z<e>\<LLL>\<fields…>\ CR``. The CRC is this package's
:func:`~pydmp.testing.crc.crc16_arc`, never pydmp's, so a CRC or byte-span bug in the library and one here
cannot cancel out.
"""

import asyncio
from collections.abc import Iterator, Sequence
from typing import Final, Self, final

from .crc import crc16_arc

_STX: Final = b"\x02"
_CR: Final = b"\r"
_NAME_WIDTH: Final = 16
_NAMED: Final = ("z ", "a ", "u ", "v ")
_LENGTH_FIELD: Final = "\\000\\"
_CRC_FLIP: Final = 0xFFFF
_CHUNK_GAP: Final = 0.01
_MAX_LENGTH: Final = 999  # LLL: 3 digits
_MAX_MINUTES: Final = 99999  # min5: 5 digits
QUIET: Final = 0.1
"""Seconds without a byte after which :meth:`S3Client.send` stops waiting for replies."""


def _padded(sub: str) -> str:
    """Pad a zone, area, user or device name to 16 characters (the panel option "Names padded").

    Only ``z``/``a``/``u``/``v`` sub-messages carry a name; the type code (``t "BU``) and qualifiers are not
    padded.
    """
    if not sub.startswith(_NAMED):
        return sub
    number, quote, name = sub.partition('"')
    return f"{number}{quote}{name.ljust(_NAME_WIDTH)}" if quote else sub


def s3_body(event: str, *subs: str, pad_names: bool = False) -> str:
    r"""Build an event body: ``Z<e>\<LLL>\`` and each sub-message terminated by ``\``.

    ``LLL`` is the length "from ``Z`` through CR", so the reference example body
    ``Za\042\t "BU\z 003"FRONT DOOR\a 001"MAIN\`` (41 characters) gets ``042``.

    Args:
        event: The event definition, e.g. ``"Za"``.
        *subs: Sub-messages without their terminator, e.g. ``'t "BU'``, ``'z 003"FRONT DOOR'``.
        pad_names: Pad every zone, area, user and device name to 16 characters, as a panel with name
            padding on sends it.

    Returns:
        The body, as the panel writes it after ``&<min5>``.

    Raises:
        ValueError: If ``LLL`` would exceed 999 (3 digits); build a deliberately invalid body by hand.
    """
    tail = "".join(f"{_padded(sub) if pad_names else sub}\\" for sub in subs)
    length = len(event) + len(_LENGTH_FIELD) + len(tail) + len(_CR)
    if length > _MAX_LENGTH:
        raise ValueError(f"LLL {length} does not fit 3 digits")
    return f"{event}\\{length:03d}\\{tail}"


def s3_frame(
    body: str,
    *,
    account: str = "    1",
    minutes_ago: int = 0,
    sign: str = "&",
    corrupt_crc: bool = False,
    lower_hex: bool = False,
) -> bytes:
    """Build one whole frame, STX through CR.

    Args:
        body: The event body (:func:`s3_body`), or any text for a non-event line.
        account: The 5-character account field, right-justified (``"    1"`` or ``"00001"``).
        minutes_ago: Minutes since the event occurred (0-99999).
        sign: ``"&"`` or ``"/"``, the character before the minutes field.
        corrupt_crc: Write a CRC that does not match the line (every bit flipped).
        lower_hex: Write the CRC in lowercase hex.

    Returns:
        ``STX CRC4 SP SP acct5 SP <sign><min5> body CR``; the CRC covers every byte after the CRC field,
        CR excluded. Text is encoded as Latin-1, one byte per character.

    Raises:
        ValueError: If ``minutes_ago`` is outside 0-99999 (``min5`` is 5 digits).
    """
    if not 0 <= minutes_ago <= _MAX_MINUTES:
        raise ValueError(f"min5 is 5 digits: {minutes_ago} is outside 0-{_MAX_MINUTES}")
    span = f"  {account} {sign}{minutes_ago:05d}{body}".encode("latin-1")
    crc = crc16_arc(span) ^ (_CRC_FLIP if corrupt_crc else 0)
    digits = f"{crc:04x}" if lower_hex else f"{crc:04X}"
    return _STX + digits.encode("ascii") + span + _CR


def _pieces(data: bytes, chunks: Sequence[int]) -> Iterator[bytes]:
    start = 0
    for size in chunks:
        yield data[start : start + size]
        start += size
    if start < len(data):
        yield data[start:]


@final
class S3Client:
    """A panel's side of one Serial 3 connection: send bytes, collect the listener's ACK/NAK replies.

    Use as an async context manager; the connection opens on the first :meth:`send`.
    """

    def __init__(self, host: str, port: int, *, quiet: float = QUIET) -> None:
        """Create an unconnected client.

        Args:
            host: The listener's address.
            port: The listener's port.
            quiet: Seconds without a reply byte after which :meth:`send` returns.
        """
        self._host, self._port, self._quiet = host, port, quiet
        self._streams: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
        self._buffer = b""
        self._eof = False

    @property
    def closed(self) -> bool:
        """Whether the listener has closed the connection (end of stream or a reset seen)."""
        return self._eof

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self._streams is None:
            self._streams = await asyncio.open_connection(self._host, self._port)
        return self._streams

    async def send(self, data: bytes, *, chunks: Sequence[int] = ()) -> list[bytes]:
        """Write ``data`` and return the replies that arrive until the line goes quiet.

        Args:
            data: Bytes to send, e.g. one or more :func:`s3_frame` results.
            chunks: Sizes of the first writes; the rest goes in one last write. Writes are spaced apart, so
                the listener reads them separately.

        Returns:
            Each complete reply, STX through CR, in arrival order (``[]`` when none came). A listener that closes
            the connection, with a clean FIN or a reset (it closed with bytes unread), ends the stream:
            :attr:`closed` is then true.
        """
        reader, writer = await self._open()
        try:
            for index, piece in enumerate(_pieces(data, chunks)):
                if index:
                    await asyncio.sleep(_CHUNK_GAP)
                writer.write(piece)
                await writer.drain()
            while not self._eof:
                try:
                    chunk = await asyncio.wait_for(reader.read(1024), self._quiet)
                except TimeoutError:
                    break
                self._eof = not chunk
                self._buffer += chunk
        except ConnectionError:
            self._eof = True
        *replies, self._buffer = self._buffer.split(_CR)
        return [reply + _CR for reply in replies]

    async def wait_closed(self, seconds: float = 5.0) -> bool:
        """Wait for the listener to close the connection.

        Args:
            seconds: How long to wait.

        Returns:
            Whether the connection was closed (end of stream or a reset) within ``seconds``.
        """
        reader, _ = await self._open()
        try:
            async with asyncio.timeout(seconds):
                while not self._eof:
                    self._eof = not await reader.read(1024)
        except TimeoutError:
            return False
        except ConnectionError:
            self._eof = True
        return True

    async def close(self) -> None:
        """Close the connection (idempotent)."""
        streams, self._streams = self._streams, None
        if streams is not None:
            streams[1].close()
            try:
                await streams[1].wait_closed()
            except ConnectionError:
                return

    async def __aenter__(self) -> Self:
        """Enter: the client, not yet connected.

        Returns:
            This client.
        """
        return self

    async def __aexit__(self, *exc: object) -> None:
        """Exit: close the connection."""
        await self.close()
