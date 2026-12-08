"""Field converters and the page splitter shared by the programming pages.

Pure: nothing is logged, and an error names the page and field only and chains no cause (row text stays out
of messages).
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final

from ....exceptions import DMPInvalidResponseError
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, NumberedPage, decode_fixed_row, decode_numbered_page, decode_numbered_rows
from ...replies import Data
from ..profiles import decode_areas_mask

_UNWRITTEN: Final = "-"
_YES: Final = "Y"
_NO_OUTPUT: Final = frozenset({"000", "---"})
_SELECTOR_WIDTH: Final = 3
_SELECTOR_FIRST: Final = frozenset("0123456789DGF")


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


def output(text: str) -> str | None:
    """An output selector as sent (``001``, ``Dnn``, ``Gnn``, ``Fnn``); ``000`` (none) and unwritten are ``None``.

    Raises:
        ValueError: If ``text`` is not 3 digits, or a ``D``/``G``/``F`` and 2 digits.
    """
    if text in _NO_OUTPUT:
        return None
    if len(text) != _SELECTOR_WIDTH or text[0] not in _SELECTOR_FIRST:
        raise ValueError("not an output selector")
    number(text[1:])
    return text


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


def decode_record_page[T](
    data: Data,
    root: str,
    *,
    level: FirmwareLevel,
    layouts: LayoutTable[dict[str, str]],
    build: Callable[[Mapping[str, str]], T],
    fill: str,
) -> NumberedPage[T]:
    """Decode a page of fixed-width records with no name and no ``0x1E`` (``*ZK``), then its ``fill``.

    Records are cut every ``layout.length`` characters up to the first one starting ``-``; a short last
    record is malformed (counted in ``skipped``), never part of the fill.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not a ``root`` page ending in ``fill``, or text other than
            ``-`` follows the first record that starts with ``-``.
    """
    layout = layouts.select(level)
    if data.root != root:
        raise DMPInvalidResponseError(f"*{root} page: a reply with another root")
    payload, width = data.payload, layout.length
    end = next((start for start in range(0, len(payload), width) if payload[start] == _UNWRITTEN), len(payload))
    if not payload.endswith(fill) or payload[end:].strip(_UNWRITTEN):
        raise DMPInvalidResponseError(f"*{root} page without its {fill} fill")
    return decode_numbered_rows(
        [payload[start : start + width] for start in range(0, end, width)],
        root,
        number_width=layout.fields[0].width,
        decode=lambda row: build(decode_fixed_row(row, layout)),
    )
