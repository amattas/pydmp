r"""Serial 3 (PC Log) frame header, CRC-16/ARC and replies (pure; never logs).

docs/protocol.md "Realtime events (Serial 3 / PC Log)":
``STX <CRC4> SP SP <acct5> SP &<min5> Z<e>\<LLL>\<fields…>\ CR``. ``CRC4`` is 4 ASCII hex digits of
CRC-16/ARC (poly ``0xA001`` reflected, init 0) over the rest of the line after the CRC field, CR excluded.
``acct5`` is right-justified and space-padded. ``&<min5>`` (or ``/<min5>``) is the minutes since the event
occurred. ``LLL`` is the length from ``Z`` through CR; it is read, not enforced (**[bench]**). Each frame is
answered ACK ``STX <acct5> 0x06 CR`` or, on a bad CRC, NAK ``STX <acct5> 0x15 CR``.

An event-history row ("Get time / event history ``?EM`` ``?EI``") is the same header without STX, CRC and the
two spaces: ``<acct5> SP /<min5> Z<e>\<LLL>\…`` with the CR stripped (:func:`parse_history_row`).
"""

from dataclasses import dataclass
from typing import Final, final

from ..exceptions import DMPInvalidResponseError
from .model import S3Message

__all__ = ["S3Frame", "ack_bytes", "message_from_body", "nak_bytes", "parse_frame", "parse_history_row"]

_STX: Final = 0x02
_CR: Final = b"\r"
_ACK: Final = b"\x06"
_NAK: Final = b"\x15"
_POLY: Final = 0xA001
_CRC_END: Final = 5  # STX + 4 hex digits
_ACCOUNT: Final = slice(7, 12)  # after STX, CRC4 and two spaces
_HEADER: Final = _ACCOUNT.stop
_HEX: Final = frozenset(b"0123456789abcdefABCDEF")
_MINUTES_SIGNS: Final = (b"&", b"/")
_MINUTES: Final = slice(2, 7)  # after the SP and the sign
_MINUTES_WIDTH: Final = 5
_LENGTH_DIGITS: Final = 3
_TYPE: Final = "t "
_ROW_ACCOUNT: Final = slice(0, 5)


@final
@dataclass(frozen=True, slots=True)
class S3Frame:
    """One checked frame header and its body.

    Attributes:
        account_field: The 5 account bytes, exactly as received (echoed in the reply).
        crc_valid: Whether the CRC field matches the CRC-16/ARC of the rest of the line; ``True`` for a history
            row, which carries no CRC.
        minutes_ago: Minutes since the event occurred, or ``None`` when the header has no ``&``/``/`` and 5
            digits (not an event frame).
        length: The ``LLL`` field of an event body, or ``None`` when absent; not checked against the body.
        body: The text after the minutes field (after the account when there is none), Latin-1 decoded.
    """

    account_field: bytes
    crc_valid: bool
    minutes_ago: int | None
    length: int | None
    body: str


def _crc16_arc(data: bytes) -> int:
    """CRC-16/ARC: reflected polynomial ``0xA001``, initial value 0, no final XOR."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ _POLY if crc & 1 else crc >> 1
    return crc


def _length(body: str) -> int | None:
    r"""The ``LLL`` of ``Z<e>\<LLL>\…``, or ``None``."""
    digits, end, _ = body.partition("\\")[2].partition("\\")
    if not end or len(digits) != _LENGTH_DIGITS or not (digits.isascii() and digits.isdecimal()):
        return None
    return int(digits)


def _account_valid(account: bytes) -> bool:
    """A 5-character right-justified account: digits after any leading spaces (empty is not a digit run)."""
    return len(account) == _ROW_ACCOUNT.stop and account.lstrip(b" ").isdigit()


def _split_header(account: bytes, rest: bytes, *, crc_valid: bool) -> S3Frame:
    """Read ``SP [&/]<min5>`` after the account and split off the body (no minutes field: not an event)."""
    minutes = rest[_MINUTES]
    if rest[:1] == b" " and rest[1:2] in _MINUTES_SIGNS and len(minutes) == _MINUTES_WIDTH and minutes.isdigit():
        body = rest[_MINUTES.stop :].decode("latin-1")
        return S3Frame(account, crc_valid, int(minutes), _length(body), body)
    return S3Frame(account, crc_valid, None, None, rest.decode("latin-1"))


def parse_frame(line: bytes) -> S3Frame:
    """Check one line's header and CRC and split off its body.

    Args:
        line: One line from STX up to, not including, its CR (as split from the stream).

    Returns:
        The header fields and body; a bad CRC is reported in ``crc_valid``, not raised.

    Raises:
        DMPInvalidResponseError: If the line is not ``STX``, 4 hex digits, two spaces and a 5-character
            right-justified account (digits after any leading spaces); such a line gets no reply. The message
            gives only the length.
    """
    account = line[_ACCOUNT]
    if (
        len(line) < _HEADER
        or line[0] != _STX
        or not set(line[1:_CRC_END]) <= _HEX
        or line[_CRC_END : _ACCOUNT.start] != b"  "
        or not _account_valid(account)
    ):
        raise DMPInvalidResponseError(f"not a Serial 3 frame ({len(line)} bytes)")
    crc_valid = int(line[1:_CRC_END], 16) == _crc16_arc(line[_CRC_END:])
    return _split_header(account, line[_HEADER:], crc_valid=crc_valid)


def parse_history_row(row: str) -> S3Frame:
    r"""Read one ``?EI`` history row: the Serial 3 header without STX or CRC, then the event body.

    Args:
        row: One row as split from a ``+EI`` page: ``<acct5> /<min5>Z<e>\<LLL>\…`` (CR stripped).

    Returns:
        The header fields and body; ``crc_valid`` is ``True`` (history rows carry no CRC) and ``minutes_ago`` is
        the row's age.

    Raises:
        DMPInvalidResponseError: If the row does not start with a 5-character right-justified account
            (digits after any leading spaces), `` /``, 5 digits and a ``Z`` event body, or holds a character
            outside Latin-1. The message gives only the length.
    """
    try:
        raw = row.encode("latin-1")
    except UnicodeEncodeError:
        raise DMPInvalidResponseError(f"not a history row ({len(row)} characters)") from None
    account = raw[_ROW_ACCOUNT]
    frame = _split_header(account, raw[_ROW_ACCOUNT.stop :], crc_valid=True)
    if not _account_valid(account) or raw[6:7] != b"/" or frame.minutes_ago is None or frame.body[:1] != "Z":
        raise DMPInvalidResponseError(f"not a history row ({len(row)} characters)")
    return frame


def message_from_body(account: str, body: str, *, minutes_ago: int = 0) -> S3Message:
    r"""Split an event body into an :class:`S3Message`.

    Args:
        account: The frame's account field (surrounding spaces are removed).
        body: The body, ``Z<e>\<LLL>\<fields…>\``.
        minutes_ago: Minutes since the event occurred.

    Returns:
        The message: ``definition`` is the first two characters, ``type_code`` the first ``t`` sub-message
        without its quote (``Zs``: the system-message number).
    """
    fields = body.split("\\")
    type_code = next(
        (
            part[len(_TYPE) :].strip().split(" ")[0].strip('"')
            for part in fields
            if part.startswith(_TYPE) and len(part) > len(_TYPE)
        ),
        None,
    )
    return S3Message(
        account=account.strip(),
        definition=body[:2],
        type_code=type_code,
        fields=fields,
        raw=body,
        minutes_ago=minutes_ago,
    )


def ack_bytes(frame: S3Frame) -> bytes:
    """The ACK for ``frame``: ``STX <acct5> 0x06 CR``, the account echoed verbatim.

    Args:
        frame: A frame with a valid CRC.

    Returns:
        The reply bytes.
    """
    return bytes([_STX]) + frame.account_field + _ACK + _CR


def nak_bytes(frame: S3Frame) -> bytes:
    """The NAK for ``frame``: ``STX <acct5> 0x15 CR``, the account echoed verbatim.

    Args:
        frame: A frame with a bad CRC.

    Returns:
        The reply bytes.
    """
    return bytes([_STX]) + frame.account_field + _NAK + _CR
