"""``!U`` profile rows: the inverse of the ``?U`` decoder over the same layouts (docs/protocol.md "Writes (hazardous)").

Empty schedule and private-door cells are packed last (the decoder drops them, so cell positions are not kept;
whether they matter is open item 9 **[bench]**). Pure: nothing is logged, and no message carries a value.
"""

from collections.abc import Collection
from typing import Final

from ...model.snapshot import FirmwareLevel
from ...model.users import UserProfile
from ..fields import AREA_MAX, Digits
from ..pages.profiles import PROFILE_ROWS
from ..rows import EncodedRow
from ._rows import invalid, name_text, place, present_fields, render, slot_cells

_MENU_MASKS: Final = 4
_MASK_DIGITS: Final = 8
_NIBBLE: Final = 4
_DOOR_SLOTS: Final = 4
_BUS_DOORS: Final = 16


def encode_areas_mask(areas: Collection[int]) -> str:
    """Encode areas as a ``?U`` mask: 8 hex digits, least-significant nibble first, bits reversed per nibble.

    The inverse of :func:`pydmp.wire.pages.profiles.decode_areas_mask`: area ``a`` is bit ``a - 1``, digit
    ``(a - 1) // 4``, value ``0x8 >> ((a - 1) % 4)`` (areas 1, 2, 5, 32 → ``C8000001``; open item 5 **[bench]**).

    Args:
        areas: Area numbers 1-32, in any order.

    Returns:
        The 8 uppercase hex digits.

    Raises:
        DMPInvalidParameterError: If an area is not an ``int`` 1-32 or repeats.
    """
    area = Digits("areas", 2, 1, AREA_MAX)
    bits = [int(render(area.render, number)) - 1 for number in areas]
    if len(set(bits)) != len(bits):
        raise invalid("areas", "must not repeat an area")
    digits = [sum(0x8 >> (bit % _NIBBLE) for bit in bits if bit // _NIBBLE == digit) for digit in range(_MASK_DIGITS)]
    return "".join(f"{value:X}" for value in digits)


def encode_profile_row(profile: UserProfile, *, level: FirmwareLevel) -> EncodedRow:
    """Encode one ``!U`` row: the ``?U`` layout for ``level`` (name at 64, 52 or 49).

    Up to level 181 the panel ORs the stored menu byte 4 bits 3-6 back in (docs/protocol.md "Writes"): the mask is
    sent as given, but a write cannot clear those bits.

    Args:
        profile: The profile; it must carry exactly the fields the layout has (``None`` for the others).
        level: The panel's firmware level.

    Returns:
        The row, its name ending in ``0x1E``.

    Raises:
        DMPInvalidParameterError: If a field is out of range: profile 1-100 (``000`` reads as all-zero), areas 1-32,
            output group 0-20, menu masks 0-255, at most 8 schedules 1-99 (``00`` is stored as none), re-arm delay
            and audit days 0-999, at most 4 private doors 1-16, a name of at most 32 printable characters, the
            level's fields set and no others.
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPProtocolError: If the layout table and the encoder disagree.
    """
    layout = PROFILE_ROWS.select(level)
    optional = {"inactive_audit_days": profile.inactive_audit_days, "private_doors": profile.private_doors}
    present = present_fields(layout, optional, "profile")
    if len(profile.menu_options) != _MENU_MASKS:
        raise invalid("profile.menu_options", "must hold 4 masks")
    menu = Digits("profile.menu_options", 3, 0, 255)
    schedule = Digits("profile.schedules", 2, 1, 99)
    rendered = {
        "number": render(Digits("profile.number", 3, 1, 100).render, profile.number),
        "arm_disarm_areas": encode_areas_mask(profile.arm_disarm_areas),
        "access_areas": encode_areas_mask(profile.access_areas),
        "output_group": render(Digits("profile.output_group", 3, 0, 20).render, profile.output_group),
        "menu_options": "".join(f"{int(render(menu.render, mask)):02X}" for mask in profile.menu_options),
        "schedules": slot_cells("profile.schedules", profile.schedules, slots=8, number=schedule, empty="--"),
        "rearm_delay": render(Digits("profile.rearm_delay", 3, 0, 999).render, profile.rearm_delay),
    }
    if "inactive_audit_days" in present:
        audit = Digits("profile.inactive_audit_days", 3, 0, 999)
        rendered["inactive_audit_days"] = render(audit.render, profile.inactive_audit_days)
    if "private_doors" in present:
        door = Digits("profile.private_doors", 3, 1, _BUS_DOORS)  # "?U": 001-016; wireless 5xx unestablished
        rendered["private_doors"] = slot_cells(
            "profile.private_doors", profile.private_doors or (), slots=_DOOR_SLOTS, number=door, empty="000"
        )
    return place(layout, rendered, name_text("profile.name", profile.name), "profile")
