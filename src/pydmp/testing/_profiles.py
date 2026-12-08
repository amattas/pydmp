"""``?U`` pager of the fake panel and the ``!U`` row reader, its inverse (docs/protocol.md "``?U<NNN>`` profiles").

Interpretations where the reference is approximate or unconfirmed:

- ``?U`` above 100 is a client violation; the fake truncates the selector to 8 bits and lists nothing for
  101-255 (the panel's reply is not in the reference).
"""

from typing import Final

from ..model.users import UserProfile
from .frames import page
from .scenario import Scenario, fixed_digits

_NUMBERED_ROWS: Final = 2
_LAST_PROFILE: Final = 100
_AUDIT_ABOVE: Final = 171
_DOORS_ABOVE: Final = 201
_PROFILE_ZERO: Final = UserProfile(
    number=0,
    arm_disarm_areas=(),
    access_areas=(),
    output_group=0,
    menu_options=(0, 0, 0, 0),
    schedules=(0,) * 8,
    rearm_delay=0,
    inactive_audit_days=0,
    private_doors=(1, 1, 1, 1),
    name="",
)
"""Profile 000's all-zero record as the panel prints it: ``00`` schedules and a zero door byte as device 001."""


def profile_page(scenario: Scenario, args: str) -> str | None:
    """Render ``?U<NNN>``: up to 2 profiles from ``NNN`` (truncated to 8 bits) inclusive + the ``----`` fill.

    A selector whose 8-bit truncation is above 100 gets the empty page. Profile 000 is always listed, as the
    scenario's profile 0 or else the all-zero record (docs/protocol.md "``?U<NNN>`` profiles"); an unpopulated
    profile 1-100 is skipped (:func:`populated`).

    Args:
        scenario: Panel state.
        args: The arguments after ``?U``.

    Returns:
        The page body, or ``None`` when ``args`` is not 3 digits.
    """
    start = fixed_digits(args, 3)
    if start is None:
        return None
    start &= 0xFF
    numbers = {profile.number for profile in scenario.profiles}
    every = (*scenario.profiles, *(() if 0 in numbers else (_PROFILE_ZERO,)))
    listed = (profile for profile in every if start <= profile.number and start <= _LAST_PROFILE and populated(profile))
    profiles = sorted(listed, key=lambda profile: profile.number)
    return page(
        "U",
        (_profile_row(profile, scenario.firmware) for profile in profiles[:_NUMBERED_ROWS]),
        "----",
    )


def populated(profile: UserProfile) -> bool:
    """Whether ``?U`` lists ``profile`` (docs/protocol.md "?U<NNN>"; the output group does not count).

    Profile 0 always; 1-100 when an area mask, menu byte 1 or 2, menu byte 3 or 4 without bit ``0x40``, or the
    audit days is nonzero.
    """
    menu = profile.menu_options
    rights = profile.arm_disarm_areas or profile.access_areas or menu[0] or menu[1]
    return profile.number == 0 or bool(rights or menu[2] & ~0x40 or menu[3] & ~0x40 or profile.inactive_audit_days)


def _mask_areas(mask: str) -> tuple[int, ...]:
    """The areas of an 8-digit mask: least-significant nibble first, each nibble's bits reversed."""
    nibbles = [int(f"{int(char, 16):04b}"[::-1], 2) for char in mask]
    return tuple(4 * digit + bit + 1 for digit, nibble in enumerate(nibbles) for bit in range(4) if nibble >> bit & 1)


def _numbers(text: str, width: int) -> tuple[int, ...]:
    """The cells' numbers; a cell starting ``-`` or of value 0 is none (``!U`` stores it as ``0xFF``)."""
    cells = (text[at : at + width] for at in range(0, len(text), width))
    return tuple(int(cell) for cell in cells if not cell.startswith("-") and int(cell))


def read_profile_row(row: str, level: int) -> UserProfile:
    """Read one ``!U`` row (without its ``0x1E``): the inverse of the fake's ``?U`` renderer.

    Args:
        row: The row as the client sent it.
        level: The panel's firmware level.

    Returns:
        The profile.

    Raises:
        ValueError: If a field does not fit the layout.
    """
    audit = level > _AUDIT_ABOVE
    doors = level > _DOORS_ABOVE
    name_at = 64 if doors else 52 if audit else 49
    if len(row) < name_at:
        raise ValueError("row shorter than its layout")
    menu = row[22:30]
    return UserProfile(
        number=int(row[:3]),
        arm_disarm_areas=_mask_areas(row[3:11]),
        access_areas=_mask_areas(row[11:19]),
        output_group=int(row[19:22]),
        menu_options=(int(menu[0:2], 16), int(menu[2:4], 16), int(menu[4:6], 16), int(menu[6:8], 16)),
        schedules=_numbers(row[30:46], 2),
        rearm_delay=int(row[46:49]),
        inactive_audit_days=int(row[49:52]) if audit else None,
        private_doors=_numbers(row[52:64], 3) if doors else None,
        name=row[name_at:],
    )


def _mask(areas: tuple[int, ...]) -> str:
    """Areas as 8 hex digits, least-significant nibble first, each nibble's bits reversed.

    Bit ``a-1`` is area ``a`` (the bit order is open item 5 **[bench]**).
    """
    value = sum(1 << (area - 1) for area in areas)
    nibbles = ((value >> (4 * digit)) & 0xF for digit in range(8))
    return "".join(f"{int(f'{nibble:04b}'[::-1], 2):X}" for nibble in nibbles)


def _profile_row(profile: UserProfile, level: int) -> str:
    """One ``?U`` row: audit days above level 171, private doors above 201 (docs/protocol.md "?U<NNN>")."""
    menu = "".join(f"{option:02X}" for option in profile.menu_options)
    schedules = "".join(f"{schedule:02d}" for schedule in profile.schedules).ljust(16, "-")
    audit = f"{profile.inactive_audit_days or 0:03d}" if level > _AUDIT_ABOVE else ""
    doors = "".join(f"{door:03d}" for door in profile.private_doors or ()).ljust(12, "0")
    return (
        f"{profile.number:03d}{_mask(profile.arm_disarm_areas)}{_mask(profile.access_areas)}"
        f"{profile.output_group:03d}{menu}{schedules}{profile.rearm_delay:03d}{audit}"
        f"{doors if level > _DOORS_ABOVE else ''}{profile.name}"
    )
