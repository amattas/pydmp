"""Request encoding and reply framing (docs/protocol.md "Framing").

A request is ``@`` + the account right-justified to 5 characters + the body + CR, with no STX. A reply
is ``STX @ SP AAAAA <body> CR`` followed by an optional NUL. :class:`FrameReader` turns a byte stream
into frames: a leading STX discards any partial frame, LF is ignored, CR on an empty buffer is ignored
and a NUL between frames is skipped.
"""

from typing import Final, final

from ..exceptions import DMPInvalidParameterError, DMPInvalidResponseError
from .fields import RECORD_END

MAX_FRAME_BYTES: Final = 4096
"""Largest frame :class:`FrameReader` buffers before it gives up on the stream."""

_STX: Final = 0x02
_LF: Final = 0x0A
_CR: Final = 0x0D
_NUL: Final = 0x00
_ACCOUNT_WIDTH: Final = 5
_WRITE_ROOTS: Final = ("!P=", "!U")  # "Writes": the only bodies whose rows end in 0x1E


def account_field(account: str) -> str:
    """Return the 5-character request account field.

    Args:
        account: Panel account, 1-5 digits; surrounding spaces are stripped.

    Returns:
        The digits right-justified to 5 characters with spaces (``"    1"``).

    Raises:
        DMPInvalidParameterError: If the account is not 1-5 ASCII digits.
    """
    digits = account.strip(" ")
    if not (1 <= len(digits) <= _ACCOUNT_WIDTH and digits.isascii() and digits.isdigit()):
        raise DMPInvalidParameterError("account must be 1-5 digits")
    return digits.rjust(_ACCOUNT_WIDTH)


def encode_request(account: str, body: str) -> bytes:
    """Encode one request frame.

    Args:
        account: Panel account, 1-5 digits; surrounding spaces are stripped and the digits are
            right-justified to 5 characters with spaces (``00001`` is kept as given).
        body: Class, root and arguments, e.g. ``"!H"``; non-empty printable ASCII (0x20-0x7E), plus the ``0x1E``
            that ends a write row's name in a ``!P=`` or ``!U`` body only ("Writes"), so no CR, LF, STX or NUL can
            end, split or smuggle a frame.

    Returns:
        ``@`` + account + body + CR.

    Raises:
        DMPInvalidParameterError: If the account or the body is invalid. The message never echoes
            the body, which may carry the remote key.
    """
    field = account_field(account)
    row_end = RECORD_END if body.startswith(_WRITE_ROOTS) else ""
    if not body or not all(" " <= char <= "~" or char == row_end for char in body):
        raise DMPInvalidParameterError("request body must be non-empty printable ASCII")
    return b"@" + field.encode("ascii") + body.encode("ascii") + b"\r"


_REPLY_PREFIX: Final = b"@ "
_REPLY_HEADER_LEN: Final = len(_REPLY_PREFIX) + _ACCOUNT_WIDTH
_ACCOUNT_CHARS: Final = frozenset(b"0123456789 ")


def strip_account(frame: bytes) -> tuple[str, str]:
    """Split one reply frame into its header account and its body.

    Only the header's shape is checked (``@``, one space, 5 characters of digits and spaces); the
    account is never compared with the session's.

    Args:
        frame: One :class:`FrameReader` frame, ``@ SP AAAAA <body>`` (no STX, CR or NUL).

    Returns:
        ``(account, body)``; the account with spaces read as ``0`` (``"00001"``), the body as text.

    Raises:
        DMPInvalidResponseError: If the header is malformed (the message gives only the length).
    """
    account = frame[len(_REPLY_PREFIX) : _REPLY_HEADER_LEN]
    if not frame.startswith(_REPLY_PREFIX) or len(account) != _ACCOUNT_WIDTH or not set(account) <= _ACCOUNT_CHARS:
        raise DMPInvalidResponseError(f"reply frame without an '@ AAAAA' header ({len(frame)} bytes)")
    return account.decode("ascii").replace(" ", "0"), frame[_REPLY_HEADER_LEN:].decode("latin-1")


@final
class FrameReader:
    """Incremental reply-frame splitter with bounded memory.

    Feed it bytes as they arrive; it returns every frame completed so far, without STX, CR or NUL,
    i.e. ``@ SP AAAAA <body>``.
    """

    def __init__(self, *, max_frame: int = MAX_FRAME_BYTES) -> None:
        """Create an empty reader.

        Args:
            max_frame: Largest frame (bytes between STX and CR) accepted before the stream is
                treated as hostile.
        """
        self._max_frame = max_frame
        self._buffer = bytearray()
        self._nuls_skipped = 0

    @property
    def nuls_skipped(self) -> int:
        """Number of NUL bytes skipped between frames so far (bench evidence for the trailing NUL)."""
        return self._nuls_skipped

    def feed(self, chunk: bytes) -> list[bytes]:
        """Consume ``chunk`` and return the frames it completes, in order.

        Args:
            chunk: Bytes read from the socket, split at any point.

        Returns:
            The completed frames; an incomplete tail stays buffered for the next call.

        Raises:
            DMPInvalidResponseError: If a frame grows past ``max_frame`` bytes. The buffer is reset,
                so the reader can be reused after a resynchronising STX.
        """
        frames: list[bytes] = []
        for byte in chunk:
            if byte == _STX:
                self._buffer.clear()
            elif byte == _CR:
                if self._buffer:
                    frames.append(bytes(self._buffer))
                    self._buffer.clear()
            elif byte == _NUL and not self._buffer:
                self._nuls_skipped += 1
            elif byte != _LF:
                if len(self._buffer) >= self._max_frame:
                    self._buffer.clear()
                    raise DMPInvalidResponseError(f"reply frame longer than {self._max_frame} bytes")
                self._buffer.append(byte)
        return frames
