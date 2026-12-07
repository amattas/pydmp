"""Field converters and the page splitter shared by the programming pages.

Pure: nothing is logged, and an error names the page and field only and chains no cause (row text stays out
of messages).
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final

from ....exceptions import DMPInvalidResponseError
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, NumberedPage, decode_fixed_row, decode_numbered_page
from ...replies import Data
from ..profiles import decode_areas_mask

_UNWRITTEN: Final = "-"
_YES: Final = "Y"


def number(text: str) -> int:
    """A decimal field.

    Raises:
        ValueError: If ``text`` is not all ASCII digits.
    """
    if not (text.isascii() and text.isdigit()):
        raise ValueError("not decimal")
    return int(text)


def bounded(last: int) -> Callable[[str], int]:
    """A decimal object number parser for 1..``last`` (zones 999, areas 32, outputs 999, devices 96).

    The returned parser raises ``ValueError`` if its text is not all ASCII digits or is outside 1..``last``.
    """

    def parse(text: str) -> int:
        if not 1 <= (value := number(text)) <= last:
            raise ValueError("out of range")
        return value

    return parse


def areas(text: str) -> tuple[int, ...]:
    """An 8-character area mask; an unwritten cell (all ``-``) is no area.

    Raises:
        ValueError: If ``text`` is neither unwritten nor 8 uppercase hex digits.
    """
    return () if text and set(text) == {_UNWRITTEN} else decode_areas_mask(text)


def flag(text: str) -> bool:
    """A Y/N field; only ``Y`` is set (``N`` and an unwritten ``-`` are not)."""
    return text == _YES


def convert[T](fields: Mapping[str, str], page: str, field: str, parse: Callable[[str], T]) -> T:
    """Parse one field.

    Raises:
        DMPInvalidResponseError: If ``parse`` rejects it; the message names the page and field only.
    """
    try:
        return parse(fields[field])
    except ValueError:
        raise DMPInvalidResponseError(f"*{page} row: malformed {field}") from None


def raw(fields: Mapping[str, str]) -> Mapping[str, str]:
    """The row's fields without its name, read-only."""
    return MappingProxyType({key: text for key, text in fields.items() if key != "name"})


def decode_page[T](
    data: Data,
    root: str,
    *,
    level: FirmwareLevel,
    layouts: LayoutTable[dict[str, str]],
    build: Callable[[Mapping[str, str]], T],
    final_row: bool = False,
) -> NumberedPage[T]:
    """Decode one programming page: rows keyed by their leading number, then a ``-`` fill of any length.

    ``final_row`` is :func:`~pydmp.wire.layouts.decode_numbered_page`'s (the ``?Zi`` walk).

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not a ``root`` page ending in ``-`` fill.
    """
    layout = layouts.select(level)
    return decode_numbered_page(
        data,
        root,
        number_width=layout.fields[0].width,
        fill=None,
        decode=lambda row: build(decode_fixed_row(row, layout)),
        final_row=final_row,
    )
