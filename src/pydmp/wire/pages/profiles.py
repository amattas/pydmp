"""``?U`` profile rows by firmware level (docs/protocol.md "``?U<NNN>`` profiles").

The name starts at 49 (firmware <= 171), 52 (172-201) or 64 (> 201): :data:`PROFILE_ROWS`. Area masks are
decoded by :func:`decode_areas_mask`. Pure: nothing is logged, and an error names the field and the profile
number only and chains no cause.
"""

from collections.abc import Callable, Mapping
from typing import Final

from ...exceptions import DMPInvalidResponseError
from ...model.snapshot import FirmwareLevel
from ...model.users import UserProfile
from ..layouts import (
    NEWEST_VERIFIED_LEVEL,
    FieldSpec,
    LayoutTable,
    NumberedPage,
    RowLayout,
    decode_fixed_row,
    decode_numbered_page,
)
from ..replies import Data

_HEX: Final = frozenset("0123456789ABCDEF")
_MASK_DIGITS: Final = 8
_NIBBLE: Final = 4
_PAIR: Final = 2
_DOOR: Final = 3
_NO_SCHEDULE: Final = "--"
_NO_DOOR: Final = 0
_BASE_FIELDS: Final = (
    FieldSpec(name="number", start=0, width=3),
    FieldSpec(name="arm_disarm_areas", start=3, width=8),
    FieldSpec(name="access_areas", start=11, width=8),
    FieldSpec(name="output_group", start=19, width=3),
    FieldSpec(name="menu_options", start=22, width=8),
    FieldSpec(name="schedules", start=30, width=16),
    FieldSpec(name="rearm_delay", start=46, width=3),
)
_AUDIT: Final = FieldSpec(name="inactive_audit_days", start=49, width=3)
_DOORS: Final = FieldSpec(name="private_doors", start=52, width=12)

PROFILE_ROWS: Final = LayoutTable(
    name="profiles",
    entries=(
        (
            range(172),
            RowLayout(name="profiles_49", length=49, fields=_BASE_FIELDS, named=True),
        ),
        (
            range(172, 202),
            RowLayout(
                name="profiles_52",
                length=52,
                fields=(*_BASE_FIELDS, _AUDIT),
                named=True,
            ),
        ),
        (
            range(202, NEWEST_VERIFIED_LEVEL + 1),
            RowLayout(
                name="profiles_64",
                length=64,
                fields=(*_BASE_FIELDS, _AUDIT, _DOORS),
                named=True,
            ),
        ),
    ),
    build=dict[str, str],
)
"""``?U`` row layouts: audit days above 171, private doors above 201."""


def decode_areas_mask(text: str, *, digits: int = _MASK_DIGITS) -> tuple[int, ...]:
    """Decode an area mask: hex digits, least-significant nibble first, bits reversed within each nibble.

    Bit ``b`` of the mask is digit ``b // 4``, value ``0x8 >> (b % 4)``; it is read as area ``b + 1``
    (``C8000001`` = areas 1, 2, 5, 32; the area mapping is open item 5 **[bench]**). The ``?ZQ`` cutoff-output
    mask uses the same rule over 2 digits.

    Args:
        text: The digits as sent.
        digits: How many digits the mask has (8 for an area mask).

    Returns:
        The areas (or outputs), ascending.

    Raises:
        ValueError: If ``text`` is not ``digits`` uppercase hex digits.
    """
    if len(text) != digits or not set(text) <= _HEX:
        raise ValueError("not an area mask")
    return tuple(
        _NIBBLE * digit + bit + 1
        for digit, char in enumerate(text)
        for bit in range(_NIBBLE)
        if int(char, 16) & (0x8 >> bit)
    )


def _number(text: str) -> int:
    if not (text.isascii() and text.isdigit()):
        raise ValueError("not decimal")
    return int(text)


def _cells(text: str, width: int) -> list[str]:
    return [text[at : at + width] for at in range(0, len(text), width)]


def _schedules(text: str) -> tuple[int, ...]:
    return tuple(_number(cell) for cell in _cells(text, _PAIR) if cell != _NO_SCHEDULE)


def _doors(text: str) -> tuple[int, ...]:
    return tuple(door for cell in _cells(text, _DOOR) if (door := _number(cell)) != _NO_DOOR)


def _menu(text: str) -> tuple[int, int, int, int]:
    if not set(text) <= _HEX:
        raise ValueError("not hex")
    first, second, third, fourth = (int(cell, 16) for cell in _cells(text, _PAIR))
    return first, second, third, fourth


def _field[T](fields: Mapping[str, str], number: int, field: str, convert: Callable[[str], T]) -> T:
    """Convert one field.

    Raises:
        DMPInvalidResponseError: If ``convert`` rejects it; the message names the field and profile only.
    """
    try:
        return convert(fields[field])
    except ValueError:
        raise DMPInvalidResponseError(f"*U row {number:03d}: malformed {field}") from None


def _gated[T](fields: Mapping[str, str], number: int, field: str, convert: Callable[[str], T]) -> T | None:
    return _field(fields, number, field, convert) if field in fields else None


def _profile(fields: Mapping[str, str]) -> UserProfile:
    if not (fields["number"].isascii() and fields["number"].isdigit()):
        raise DMPInvalidResponseError("*U row: malformed number")
    number = int(fields["number"])
    return UserProfile(
        number=number,
        arm_disarm_areas=_field(fields, number, "arm_disarm_areas", decode_areas_mask),
        access_areas=_field(fields, number, "access_areas", decode_areas_mask),
        output_group=_field(fields, number, "output_group", _number),
        menu_options=_field(fields, number, "menu_options", _menu),
        schedules=_field(fields, number, "schedules", _schedules),
        rearm_delay=_field(fields, number, "rearm_delay", _number),
        inactive_audit_days=_gated(fields, number, "inactive_audit_days", _number),
        private_doors=_gated(fields, number, "private_doors", _doors),
        name=fields["name"],
    )


def decode_profile_row(row: str, *, level: FirmwareLevel) -> UserProfile:
    """Decode one ``?U`` row (without its ``0x1E``).

    Args:
        row: The row as sent.
        level: The panel's firmware level, which selects the layout.

    Returns:
        The profile.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the row is shorter than its layout or a field is malformed; the message
            names the field and the profile number only, and no cause is chained.
    """
    return _profile(PROFILE_ROWS.decode(row, level))


def decode_profile_page(data: Data, *, level: FirmwareLevel) -> NumberedPage[UserProfile]:
    """Decode one ``*U`` reply: 0-2 rows and the ``----`` fill.

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout (once per page).

    Returns:
        The page; a malformed row is counted in ``skipped`` and its number still sets ``last_number``.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not a ``*U`` page ending in ``----``.
    """
    layout = PROFILE_ROWS.select(level)
    return decode_numbered_page(
        data,
        "U",
        number_width=3,
        decode=lambda row: _profile(decode_fixed_row(row, layout)),
    )
