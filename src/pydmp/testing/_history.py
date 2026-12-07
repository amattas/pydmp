"""The fake panel's event history: ``?EM`` windows and ``?EI`` pages (docs/protocol.md "Get time / event history").

Rows are served verbatim from the scenario: the fake never computes or checks a row's ``LLL``, so the client's
row split is checked against the rows as given, not against a second copy of its own arithmetic.
"""

from collections.abc import Sequence
from typing import Final

from .scenario import fixed_digits

EMPTY_EI: Final = "+EI-----"
"""The ``?EI`` reply with no rows."""
FIRST_INDEX: Final = 0
"""**[bench]** (open item 6): the ``?EI`` index of a window's first row (``?EI`` pages "from ``00000``")."""
PAGE_BYTES: Final = 221
"""**[bench]** (open item 6): the most characters after ``+EI`` (index and rows) one page carries (the v213
emitter stops adding rows past ``0xdd``); a single longer row is still sent alone."""
_AGE: Final = slice(7, 12)


def window_rows(rows: Sequence[str], *, older: int, newer: int) -> tuple[str, ...]:
    """The rows of an ``?EM`` window: those aged ``newer``..``older`` minutes (none when ``newer > older``).

    Args:
        rows: The buffer's rows, oldest first.
        older: The older bound ``UUUUU``, minutes ago.
        newer: The newer bound ``LLLLL``, minutes ago.

    Returns:
        The rows in the window, in buffer order; a row without a 5-digit age is never in a window.
    """
    return tuple(row for row in rows if (age := fixed_digits(row[_AGE], 5)) is not None and newer <= age <= older)


def ei_page(window: Sequence[str], index: int) -> tuple[str, bool]:
    """The ``?EI<index>`` reply, and whether rows of the window remain after it.

    Args:
        window: The open window's rows.
        index: The requested index.

    Returns:
        ``+EI`` + the 5-digit index of the last row sent + the rows concatenated; :data:`EMPTY_EI` when no
        row is at ``index`` or later.
    """
    first = index - FIRST_INDEX
    rows: list[str] = []
    size = 5
    for row in window[first:] if first >= 0 else ():
        if rows and size + len(row) > PAGE_BYTES:
            break
        rows.append(row)
        size += len(row)
    if not rows:
        return EMPTY_EI, False
    return f"+EI{index + len(rows) - 1:05d}{''.join(rows)}", first + len(rows) < len(window)
