r"""``?EI`` event-history pages (docs/protocol.md "Get time / event history ``?EM`` ``?EI``").

``+EI`` + the 5-digit index of the page's **last** row (``-----`` = no rows) + rows. A row is the 5-char
space-padded account, `` /``, a 5-digit age in minutes and a Serial 3 frame with its CR stripped
(``Z<e>\LLL\…``); rows are concatenated with no separator and split by each frame's ``LLL``. Rows are only
split here: :func:`pydmp.events.frame.parse_history_row` and :mod:`pydmp.events.parser` read them (the
``wire`` -> ``events`` edge is not allowed). Pure: nothing is logged, and an error carries no row text.
"""

from typing import Final

from ...exceptions import DMPInvalidResponseError
from ..layouts import NumberedPage
from ..replies import Data

__all__ = ["decode_history_page", "split_history_rows"]

_LLL_COUNTS_CR: Final = True
r"""**[bench]** (open item 6): whether a row's ``LLL`` still counts the CR the row no longer carries. ``True``
follows the reference ("Realtime events": ``LLL`` is the length from ``Z`` through CR; the firmware writes the
frame, then strips the CR into the history row). The B3 capture pins it; until then the merge waits."""
_ROOT: Final = "EI"
_INDEX_WIDTH: Final = 5
_NO_ROWS: Final = "-" * _INDEX_WIDTH
_HEADER: Final = 12  # acct5 + " /" + 5-digit age
_ACCOUNT_CHARS: Final = frozenset("0123456789 ")
_AGE: Final = slice(7, _HEADER)
_SEPARATOR: Final = slice(5, 7)
_LENGTH: Final = slice(_HEADER + 3, _HEADER + 6)  # Z<e>\ then LLL
_MIN_ROW: Final = _HEADER + len("Z?\\LLL\\")


def _digits(text: str, width: int) -> bool:
    return len(text) == width and text.isascii() and text.isdigit()


def _starts_row(text: str) -> bool:
    """Whether ``text`` starts with a row header: account, `` /``, 5 digits, then ``Z``."""
    return (
        len(text) > _HEADER
        and set(text[:5]) <= _ACCOUNT_CHARS
        and text[_SEPARATOR] == " /"
        and _digits(text[_AGE], 5)
        and text[_HEADER] == "Z"
    )


def _row_length(text: str) -> int | None:
    r"""The length of the row ``text`` starts with, from its ``LLL``; ``None`` when there is no valid header."""
    lll = text[_LENGTH]
    if not _starts_row(text) or text[_LENGTH.start - 1] != "\\" or text[_LENGTH.stop : _LENGTH.stop + 1] != "\\":
        return None
    if not _digits(lll, 3):
        return None
    length = _HEADER + int(lll) - (1 if _LLL_COUNTS_CR else 0)
    return length if length >= _MIN_ROW else None


def _boundary(rest: str) -> bool:
    """Whether a row may end where ``rest`` starts: at the payload end, the ``-`` fill or the next row."""
    return not rest.strip("-") or _starts_row(rest)


def split_history_rows(rows: str) -> tuple[tuple[str, ...], bool]:
    """Split the rows of one ``+EI`` page by each frame's ``LLL``.

    Every row must end at the end of the payload, at the ``-`` fill or at the next row header; otherwise the
    rest of the page cannot be split and is dropped.

    Args:
        rows: The page after its 5-character index.

    Returns:
        The rows in page order, and whether the whole page was split (``False``: the remainder was dropped).
    """
    found: list[str] = []
    start = 0
    while rows[start:].strip("-"):
        length = _row_length(rows[start:])
        end = start + (length or 0)
        if length is None or end > len(rows) or not _boundary(rows[end:]):
            return tuple(found), False
        found.append(rows[start:end])
        start = end
    return tuple(found), True


def decode_history_page(data: Data) -> NumberedPage[str]:
    """Decode one ``+EI`` page into its rows, for ``iter_numbered_rows``.

    Args:
        data: The reply (root ``EI``).

    Returns:
        The page: ``records`` are the raw rows, ``last_number`` the header index (``None`` for ``-----``), and
        ``skipped`` is 1 when an unsplittable remainder was dropped (the index still advances the pager).

    Raises:
        DMPInvalidResponseError: If the root differs, the index is neither 5 digits nor ``-----``, or a
            ``-----`` page carries rows.
    """
    if data.root != _ROOT:
        raise DMPInvalidResponseError(f"+{_ROOT} page: a reply with another root")
    index, rows = data.payload[:_INDEX_WIDTH], data.payload[_INDEX_WIDTH:]
    if index == _NO_ROWS:
        if rows.strip("-"):
            raise DMPInvalidResponseError(f"+{_ROOT} page: rows after an empty index")
        return NumberedPage(records=(), last_number=None)
    if not _digits(index, _INDEX_WIDTH):
        raise DMPInvalidResponseError(f"+{_ROOT} page: the index is not {_INDEX_WIDTH} digits")
    found, clean = split_history_rows(rows)
    return NumberedPage(records=found, last_number=int(index), skipped=0 if clean else 1)
