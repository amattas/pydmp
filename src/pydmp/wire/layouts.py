"""Firmware-level row layouts (spec §3.7): fixed-width rows declared as data, one table per page.

A page whose row shape changed across firmware versions declares one :class:`RowLayout` per shape and a
:class:`LayoutTable` mapping firmware ranges to them; :meth:`LayoutTable.select` picks the layout for the
panel's level, so no code branches on a level. A level newer than the newest range uses the newest layout
(the panel layer warns once per connection above :data:`NEWEST_VERIFIED_LEVEL`) unless the table opts out
of that fallback; an older or unknown level raises :class:`~pydmp.exceptions.DMPUnsupportedFirmwareError`.
Decoders are pure and never log payloads.
"""

import contextlib
import itertools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, final

from ..exceptions import DMPInvalidResponseError, DMPUnsupportedFirmwareError
from ..model.snapshot import FirmwareLevel
from .replies import Data

NEWEST_VERIFIED_LEVEL: Final = 213
"""The newest firmware level the reference proves (docs/protocol.md "Sources and confidence": XR150 v213)."""

_RECORD_END: Final = "\x1e"
_FILL: Final = "----"
_UNUSED: Final = "-"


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


def fixed_layout(name: str, *fields: tuple[str, int], named: bool = True) -> RowLayout:
    """Build a layout from consecutive ``(field name, width)`` pairs; offsets accumulate from 0.

    A field whose name starts with ``_`` is a spacer: it takes its width but is not returned.

    Args:
        name: The layout's identifier.
        *fields: The fields in row order.
        named: The fixed part is followed by a ``0x1E``-terminated name.

    Returns:
        The layout; its length is the sum of the widths.
    """
    specs: list[FieldSpec] = []
    start = 0
    for field_name, width in fields:
        if not field_name.startswith("_"):
            specs.append(FieldSpec(name=field_name, start=start, width=width))
        start += width
    return RowLayout(name=name, length=start, fields=tuple(specs), named=named)


def template_fields(template: str, items: Mapping[str, str]) -> tuple[tuple[str, int], ...]:
    """Run-length encode a Remote Link layout string into :func:`fixed_layout`'s ``(name, width)`` pairs.

    Each run of one letter is a field named ``items[letter]``; each run of ``-`` (unused) is a spacer named
    ``_<run index>``. Offsets are left to :func:`fixed_layout`.

    Args:
        template: The layout string as Remote Link lists it, e.g. ``"aaacccddd"``.
        items: Field name by layout letter.

    Returns:
        The fields in row order.

    Raises:
        ValueError: If a letter recurs after another run or has no entry in ``items`` (a transcription error).
    """
    runs = [(letter, len(list(group))) for letter, group in itertools.groupby(template)]
    letters = [letter for letter, _ in runs if letter != _UNUSED]
    if len(letters) != len(set(letters)) or not set(letters) <= items.keys():
        raise ValueError(f"layout template {template!r}: a letter recurs or has no item")
    return tuple(
        (f"_{index}" if letter == _UNUSED else items[letter], width) for index, (letter, width) in enumerate(runs)
    )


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
        fallback: Whether a level at or past the last stop uses the newest layout; ``False`` refuses it.

    Raises:
        ValueError: If ``entries`` is empty or its ranges are not non-empty, step 1, ascending and
            non-overlapping (a declaration slip, caught at import).
    """

    name: str
    entries: tuple[tuple[range, RowLayout], ...]
    build: Callable[[Mapping[str, str]], T]
    fallback: bool = True

    def __post_init__(self) -> None:
        """Check that the ranges are non-empty, step 1 and strictly ascending, so the last entry is the newest."""
        ranges = [levels for levels, _ in self.entries]
        if not ranges or any(levels.step != 1 or not levels for levels in ranges):
            raise ValueError(f"{self.name}: a layout table needs non-empty step-1 ranges")
        if any(older.stop > newer.start for older, newer in itertools.pairwise(ranges)):
            raise ValueError(f"{self.name}: layout ranges must be oldest first and must not overlap")

    def select(self, level: FirmwareLevel) -> RowLayout:
        """The layout for ``level``: the entry whose range holds it, or the newest at or past the last stop.

        A table without ``fallback`` refuses a level at or past the last stop.

        Args:
            level: The panel's firmware level.

        Returns:
            The layout.

        Raises:
            DMPUnsupportedFirmwareError: If ``level`` is below the oldest range, in a gap between ranges, or
                at or past the last stop of a table without ``fallback``.
        """
        if self.fallback and level >= self.entries[-1][0].stop:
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


def decode_numbered_page[T](
    data: Data,
    root: str,
    *,
    number_width: int,
    decode: Callable[[str], T],
    fill: str | None = _FILL,
    final_row: bool = False,
) -> NumberedPage[T]:
    """Split a numbered page (``*P=``, ``*U``, ``*Z…``) into rows and decode each.

    The reply ends in its ``-`` fill, with or without rows; it never means "more" (docs/protocol.md "User codes
    and profiles", "Programming pages"). A row ``decode`` rejects is counted in ``skipped``, and its clear number
    (the first ``number_width`` digits) still sets ``last_number``, so the pager advances past it. Pure:
    nothing is logged.

    Args:
        data: The reply.
        root: The data root the reply must carry (e.g. ``"P="``, ``"U"``, ``"Za"``).
        number_width: Width of the clear number that starts every row.
        decode: Decodes one row (without its ``0x1E``); raises ``DMPInvalidResponseError`` when malformed.
        fill: The exact fill after the last row (``----`` by default); ``None`` accepts any run of ``-``,
            including none.
        final_row: For the ``?Zi`` walk: ``last_number`` is the final row's number or ``None``, never an error.

    Returns:
        The page.

    Raises:
        DMPInvalidResponseError: If the root differs, the page does not end in its fill, or (unless
            ``final_row``) it has rows and none starts with a number.
        DMPUnsupportedFirmwareError: If ``decode`` finds no layout for the panel's firmware.
    """
    if data.root != root:
        raise DMPInvalidResponseError(f"*{root} page: a reply with another root")
    *rows, tail = data.payload.split(_RECORD_END)
    if (tail != fill) if fill is not None else bool(tail.strip("-")):
        raise DMPInvalidResponseError(f"*{root} page without its {fill or '-'} fill")
    return decode_numbered_rows(rows, root, number_width=number_width, decode=decode, final_row=final_row)


def decode_numbered_rows[T](
    rows: Sequence[str], root: str, *, number_width: int, decode: Callable[[str], T], final_row: bool = False
) -> NumberedPage[T]:
    """Decode a numbered page's rows, already split, as :func:`decode_numbered_page` does.

    Args:
        rows: The rows, in page order.
        root: The page's data root, for error messages.
        number_width: Width of the clear number that starts every row.
        decode: Decodes one row; raises ``DMPInvalidResponseError`` when malformed.
        final_row: As for :func:`decode_numbered_page`.

    Returns:
        The page: a rejected row is counted in ``skipped`` and its clear number still sets ``last_number``.

    Raises:
        DMPInvalidResponseError: If (unless ``final_row``) there are rows and none starts with a number.
        DMPUnsupportedFirmwareError: If ``decode`` finds no layout for the panel's firmware.
    """
    records: list[T] = []
    last: int | None = None
    for row in rows:
        number = row[:number_width]
        key = int(number) if number.isascii() and number.isdigit() and len(number) == number_width else None
        if key is not None or final_row:
            last = key
        with contextlib.suppress(DMPInvalidResponseError):
            records.append(decode(row))
    if rows and last is None and not final_row:
        raise DMPInvalidResponseError(f"*{root} page: no row starts with a number")
    return NumberedPage(records=tuple(records), last_number=last, skipped=len(rows) - len(records))
