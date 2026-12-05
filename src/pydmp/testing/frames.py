"""The fake panel's own framing (docs/protocol.md "Framing"), independent of ``pydmp.wire``.

Replies are ``STX @ SP AAAAA <body> CR [NUL]`` with the account right-justified in 5 characters and
space-padded. Requests are split at CR; a leading STX discards a partial frame, LF is ignored and CR on
an empty buffer is ignored.
"""

from collections.abc import Iterable
from typing import Final

RECORD_END: Final = "\x1e"
"""Terminator of every name-carrying row of a data reply."""

_STX: Final = 0x02
_LF: Final = 0x0A
_CR: Final = 0x0D


def reply(account: str, body: str, *, nul: bool = True) -> bytes:
    """Build one reply frame.

    Args:
        account: Panel account (1-5 digits; spaces read as ``0``).
        body: Reply body, e.g. ``"*H"`` or ``"+V"``.
        nul: Append the optional NUL after CR.

    Returns:
        ``STX @ SP AAAAA body CR`` plus NUL when ``nul`` is set.

    Raises:
        ValueError: If ``account`` is not numeric.
    """
    header = b"\x02@ " + str(int(account.replace(" ", "0"))).rjust(5).encode("ascii")
    return header + body.encode("latin-1") + b"\r" + (b"\x00" if nul else b"")


def nak(account: str, token: str, *, nul: bool = True) -> bytes:
    """Build a ``-<token>`` status reply, e.g. ``nak("1", "VC")`` for a wrong remote key.

    Args:
        account: Panel account.
        token: Status token without its leading ``-``.
        nul: Append the optional NUL after CR.

    Returns:
        The reply frame.

    Raises:
        ValueError: If ``account`` is not numeric.
    """
    return reply(account, "-" + token, nul=nul)


def page(root: str, rows: Iterable[str], tail: str) -> str:
    """Build a data-reply body: ``*`` + root + each row ending in ``0x1E`` + the fixed tail.

    Args:
        root: Reply root, e.g. ``"WB"``.
        rows: Rows without their terminator.
        tail: The command's fixed ``-`` tail (``-``, ``--``, ``---`` or ``----``).

    Returns:
        The body text.
    """
    return "*" + root + "".join(row + RECORD_END for row in rows) + tail


def data(account: str, root: str, rows: Iterable[str], tail: str, *, nul: bool = True) -> bytes:
    """Build a data reply frame from :func:`page`.

    Args:
        account: Panel account.
        root: Reply root, e.g. ``"WQ"``.
        rows: Rows without their terminator.
        tail: The command's fixed ``-`` tail.
        nul: Append the optional NUL after CR.

    Returns:
        The reply frame.

    Raises:
        ValueError: If ``account`` is not numeric.
    """
    return reply(account, page(root, rows, tail), nul=nul)


def split_requests(buffer: bytes) -> tuple[list[bytes], bytes]:
    """Split the complete request frames off ``buffer``.

    Args:
        buffer: Bytes received so far.

    Returns:
        The complete frames, each ending in CR (STX and LF removed), and the incomplete remainder.
    """
    frames: list[bytes] = []
    current = bytearray()
    for byte in buffer:
        if byte == _STX:
            current.clear()
        elif byte == _CR:
            if current:
                frames.append(bytes(current) + b"\r")
                current.clear()
        elif byte != _LF:
            current.append(byte)
    return frames, bytes(current)
