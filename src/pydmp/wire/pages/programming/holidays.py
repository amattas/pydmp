"""``?ZH1``/``?ZH2`` holiday slots (docs/protocol.md "Programming pages ``?Z…``", ``?ZH1`` / ``?ZH2`` holidays).

Each reply is exactly 20 cells of 5 characters, no fill: :data:`HOLIDAY_LAYOUTS` is one cell.
"""

from collections.abc import Mapping
from typing import Final

from ....exceptions import DMPInvalidResponseError
from ....model.programming import Holiday
from ....model.snapshot import FirmwareLevel
from ...layouts import (
    LayoutTable,
    NumberedPage,
    decode_fixed_row,
    fixed_layout,
    template_fields,
)
from ...replies import Data
from ._rows import bounded, convert

_PAGE: Final = "ZH"
_SLOTS: Final = 20
_HALVES: Final[Mapping[str, int]] = {"ZH1": 0, "ZH2": _SLOTS}
"""Slot offset by reply root (``*ZH1`` slots 1-20, ``*ZH2`` slots 21-40)."""
_EMPTY: Final = "0000"
_CLASSES: Final = frozenset("ABCDEFGHIJKLMNOP")
"""``A`` + the 4-bit class index."""
_DAY: Final = bounded(31)
_MONTH: Final = bounded(12)

HOLIDAY_ITEMS: Final[Mapping[str, str]] = {"b": "class", "c": "date"}
"""Field id (Remote Link's, lower case) by layout letter."""

HOLIDAY_LAYOUTS: Final = LayoutTable(
    name="holidays",
    entries=(
        (
            range(100, 600),
            fixed_layout("holidays_v1", *template_fields("bcccc", HOLIDAY_ITEMS), named=False),
        ),
    ),
    build=dict[str, str],
    fallback=False,
)
"""``?ZH`` cell layout from level 100; the 6xx line, levels 600 and up, is refused."""


def _class(text: str) -> str:
    if text not in _CLASSES:
        raise ValueError("not a holiday class")
    return text


def _date(text: str) -> tuple[int, int]:
    """Day of month (high byte), then month (low nibble): docs/protocol.md ``?ZH``."""
    return _DAY(text[:2]), _MONTH(text[2:])


def _holiday(slot: int, fields: Mapping[str, str]) -> Holiday:
    day, month = convert(fields, _PAGE, "date", _date)
    return Holiday(
        number=slot,
        holiday_class=convert(fields, _PAGE, "class", _class),
        month=month,
        day=day,
    )


def decode_holiday_half(data: Data, *, level: FirmwareLevel) -> NumberedPage[Holiday]:
    """Decode one ``*ZH1``/``*ZH2`` reply: 20 class-day-month cells, slot numbers from the reply's half.

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout.

    Returns:
        The programmed slots; an empty ``A0000`` cell is no record, a malformed cell (class, day 1-31 or month
        1-12) is counted in ``skipped``. ``last_number`` is the half's last slot (20 or 40).

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level`` (below 100).
        DMPInvalidResponseError: If the reply is not ``*ZH1``/``*ZH2`` or is not exactly 20 cells.
    """
    layout = HOLIDAY_LAYOUTS.select(level)
    base, width = _HALVES.get(data.root), layout.length
    if base is None or len(data.payload) != _SLOTS * width:
        raise DMPInvalidResponseError(f"{layout.name}: not a {_SLOTS}-cell *ZH1/*ZH2 reply")
    records: list[Holiday] = []
    skipped = 0
    for index in range(_SLOTS):
        fields = decode_fixed_row(data.payload[index * width : (index + 1) * width], layout)
        if fields["date"] == _EMPTY:
            continue
        try:
            records.append(_holiday(base + index + 1, fields))
        except DMPInvalidResponseError:
            skipped += 1
    return NumberedPage(records=tuple(records), last_number=base + _SLOTS, skipped=skipped)
