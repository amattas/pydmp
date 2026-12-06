"""Firmware-level row layouts (spec §3.7): fixed-width rows declared as data, one table per page.

A page whose row shape changed across firmware versions declares one :class:`RowLayout` per shape and a
:class:`LayoutTable` mapping firmware ranges to them; :meth:`LayoutTable.select` picks the layout for the
panel's level, so no code branches on a level. A level newer than the newest range uses the newest layout
(the panel layer warns once per connection above :data:`NEWEST_VERIFIED_LEVEL`); an older or unknown level
raises :class:`~pydmp.exceptions.DMPUnsupportedFirmwareError`. Decoders are pure and never log payloads.
"""

import contextlib
import itertools
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, final

from ..exceptions import DMPInvalidResponseError, DMPUnsupportedFirmwareError
from ..model.snapshot import FirmwareLevel
from .replies import Data

NEWEST_VERIFIED_LEVEL: Final = 213
"""The newest firmware level the reference proves (docs/protocol.md "Sources and confidence": XR150 v213)."""

_RECORD_END: Final = "\x1e"
_FILL: Final = "----"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class FieldSpec:
    """One fixed-width field of a row.

    Attributes:
        name: The key the field's text is returned under.
        start: Offset of the first character.
        width: Number of characters.
    """

    name: str
    start: int
    width: int


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class RowLayout:
    """The fixed part of one row shape.

    Attributes:
        name: Identifier used in error messages (never the payload).
        length: Length of the fixed part.
        fields: The fixed-width fields, each inside ``length``.
        named: The fixed part is followed by a name ending at ``0x1E`` (returned under ``"name"``); when
            false the row is exactly ``length`` characters.

    Raises:
        ValueError: If a field does not lie inside ``length``, two fields share a name, or a named layout has a
            field called ``"name"`` (declaration slips that would drop a field, caught at import).
    """

    name: str
    length: int
    fields: tuple[FieldSpec, ...]
    named: bool = False

    def __post_init__(self) -> None:
        """Check that every field lies inside the fixed part and has its own key in the decoded row."""
        if any(spec.start < 0 or spec.width < 1 or spec.start + spec.width > self.length for spec in self.fields):
            raise ValueError(f"{self.name}: a layout field outside its {self.length} characters")
        keys = [spec.name for spec in self.fields] + (["name"] if self.named else [])
        if len(set(keys)) != len(keys):
            raise ValueError(f"{self.name}: duplicate or reserved layout field name")


def decode_fixed_row(text: str, layout: RowLayout) -> dict[str, str]:
    """Slice ``text`` into the layout's fields.

    Args:
        text: One row (a data reply's payload, or one record of it).
        layout: Its layout.

    Returns:
        Each field's raw text by name, plus ``"name"`` (the tail up to ``0x1E``) for a named layout.

    Raises:
        DMPInvalidResponseError: If ``text`` is shorter than the layout, or longer for an unnamed one; the
            message names the layout only.
    """
    if len(text) < layout.length or (not layout.named and len(text) != layout.length):
        raise DMPInvalidResponseError(f"{layout.name}: a {len(text)}-character row, expected {layout.length}")
    fields = {spec.name: text[spec.start : spec.start + spec.width] for spec in layout.fields}
    if layout.named:
        fields["name"] = text[layout.length :].partition(_RECORD_END)[0]
    return fields


def decode_row[T](text: str, layout: RowLayout, build: Callable[[Mapping[str, str]], T]) -> T:
    """Decode one row with :func:`decode_fixed_row` and convert its fields with ``build``.

    Args:
        text: The row.
        layout: Its layout.
        build: Converts the field texts into the value; raises ``ValueError`` on a malformed field.

    Returns:
        The value.

    Raises:
        DMPInvalidResponseError: If the row does not fit the layout or ``build`` rejects a field; the
            message names the layout only.
    """
    fields = decode_fixed_row(text, layout)
    try:
        return build(fields)
    except ValueError as exc:
        raise DMPInvalidResponseError(f"{layout.name}: a malformed field") from exc


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LayoutTable[T]:
    """The row layouts of one page by firmware range.

    Attributes:
        name: The page, e.g. ``"profiles"``.
        entries: ``(firmware range, layout)`` pairs, oldest first, ranges ascending (gaps allowed).
        build: Converts a row's field texts into the page's value type.

    Raises:
        ValueError: If ``entries`` is empty or its ranges are not non-empty, step 1, ascending and
            non-overlapping (a declaration slip, caught at import).
    """

    name: str
    entries: tuple[tuple[range, RowLayout], ...]
    build: Callable[[Mapping[str, str]], T]

    def __post_init__(self) -> None:
        """Check that the ranges are non-empty, step 1 and strictly ascending, so the last entry is the newest."""
        ranges = [levels for levels, _ in self.entries]
        if not ranges or any(levels.step != 1 or not levels for levels in ranges):
            raise ValueError(f"{self.name}: a layout table needs non-empty step-1 ranges")
        if any(older.stop > newer.start for older, newer in itertools.pairwise(ranges)):
            raise ValueError(f"{self.name}: layout ranges must be oldest first and must not overlap")

    def select(self, level: FirmwareLevel) -> RowLayout:
        """The layout for ``level``: the entry whose range holds it, or the newest at or past the last stop.

        Args:
            level: The panel's firmware level.

        Returns:
            The layout.

        Raises:
            DMPUnsupportedFirmwareError: If ``level`` is below the oldest range or in a gap between ranges.
        """
        if level >= self.entries[-1][0].stop:
            return self.entries[-1][1]
        for levels, layout in self.entries:
            if level in levels:
                return layout
        raise DMPUnsupportedFirmwareError(level)

    def decode(self, text: str, level: FirmwareLevel) -> T:
        """Decode one row with the layout :meth:`select` picks for ``level``.

        Args:
            text: The row.
            level: The panel's firmware level.

        Returns:
            The value ``build`` makes.

        Raises:
            DMPUnsupportedFirmwareError: If no layout covers ``level``.
            DMPInvalidResponseError: If the row does not fit the layout or a field is malformed.
        """
        return decode_row(text, self.select(level), self.build)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class NumberedPage[T]:
    """One decoded page of a numbered query (``?P=``, ``?U``), paged by ``<last + 1>``.

    Attributes:
        records: The well-formed rows, in page order.
        last_number: The clear number of the page's last row, malformed or not (so a skipped row still
            advances the pager); ``None`` when the page has no row.
        skipped: How many malformed rows were dropped.
    """

    records: tuple[T, ...]
    last_number: int | None
    skipped: int = 0


def decode_numbered_page[T](data: Data, root: str, *, number_width: int, decode: Callable[[str], T]) -> NumberedPage[T]:
    """Split a ``*P=``/``*U`` page into rows and decode each (docs/protocol.md "User codes and profiles").

    Every reply ends in the ``----`` fill, with or without rows; it never means "more". A row ``decode`` rejects
    is counted in ``skipped``, and its clear number (the first ``number_width`` digits) still sets
    ``last_number``, so the pager advances past it. Pure: nothing is logged.

    Args:
        data: The reply.
        root: The data root the reply must carry (``"P="`` or ``"U"``).
        number_width: Width of the clear number that starts every row.
        decode: Decodes one row (without its ``0x1E``); raises ``DMPInvalidResponseError`` when malformed.

    Returns:
        The page.

    Raises:
        DMPInvalidResponseError: If the root differs, the page does not end in ``----``, or it has rows and none
            starts with a number.
        DMPUnsupportedFirmwareError: If ``decode`` finds no layout for the panel's firmware.
    """
    if data.root != root:
        raise DMPInvalidResponseError(f"*{root} page: a reply with another root")
    *rows, tail = data.payload.split(_RECORD_END)
    if tail != _FILL:
        raise DMPInvalidResponseError(f"*{root} page without its {_FILL} fill")
    records: list[T] = []
    last: int | None = None
    for row in rows:
        if (number := row[:number_width]).isascii() and number.isdigit() and len(number) == number_width:
            last = int(number)
        with contextlib.suppress(DMPInvalidResponseError):
            records.append(decode(row))
    if rows and last is None:
        raise DMPInvalidResponseError(f"*{root} page: no row starts with a number")
    return NumberedPage(records=tuple(records), last_number=last, skipped=len(rows) - len(records))
