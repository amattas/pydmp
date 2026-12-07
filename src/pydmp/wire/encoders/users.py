"""``!P=`` user rows and ``!U`` profile rows: the inverse of the ``?P=``/``?U`` decoders over the same layouts.

docs/protocol.md "Writes (hazardous)": a row mirrors the read row with the same obfuscation, its name ends in
``0x1E``. Each field is rendered at the ``start``/``width`` of the panel's :class:`~pydmp.wire.layouts.RowLayout`,
so no offset is written here. On a ``!V2`` session the panel skips its own duplicate-code and forbidden-code
checks, so :func:`validate_user_write` makes them. Empty schedule and private-door slots are packed last (the
decoders drop them, so slot positions are not kept). Pure: nothing is logged, and no message carries a code, a
PIN or a row, nor chains a cause.
"""

from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Final

from ...crypto import row_seed, xor_secret_block
from ...exceptions import DMPInvalidParameterError, DMPProtocolError
from ...model.snapshot import FirmwareLevel
from ...model.users import UserCode, UserProfile
from ..fields import _ROW_TOKEN, AREA_MAX, RECORD_END, Digits, EncodedRow, Flag, RowKind, Text
from ..layouts import RowLayout
from ..pages.profiles import PROFILE_ROWS
from ..pages.users import USER_ROWS

_PIN_DIGITS: Final = 6
_PROFILE_SLOTS: Final = 4
_NO_PROFILE: Final = 255
_FILL: Final = "F"
_UNUSED: Final = "-"
_NAME_MAX: Final = 32  # "Writes": a row's name is read up to 32 bytes ending at 0x1E
_MASK_DIGITS: Final = 8
_NIBBLE: Final = 4
_TRIPLET: Final = 3
_DATE_DIGITS: Final = 6
_DOOR_SLOTS: Final = 4
_BUS_DOORS: Final = 16
_CODE_LENGTHS: Final = range(4, 7)  # project rule: a user code or PIN is 4-6 digits
_FORBIDDEN_CODES: Final = frozenset({0, 984, 6653, 2313, 8144})  # "Writes": the panel's own forbidden values
_FLAGS: Final = ("active", "send_code_to_locks", "temporary")


def _invalid(field: str, rule: str) -> DMPInvalidParameterError:
    return DMPInvalidParameterError(f"{field}: {rule}")


def _render(field: Callable[[object], str], value: object) -> str:
    """Render one value; a field error is re-raised without its cause (no value can leak through it)."""
    try:
        return field(value)
    except DMPInvalidParameterError as exc:
        raise DMPInvalidParameterError(str(exc)) from None


def _digits(field: str, text: str, width: int) -> str:
    """``text`` if it is at most ``width`` ASCII digits (empty allowed)."""
    if not (isinstance(text, str) and text.isascii() and (text.isdigit() or not text) and len(text) <= width):
        raise _invalid(field, f"must be at most {width} decimal digits")
    return text


def _date(field: str, text: object) -> str:
    if not (isinstance(text, str) and len(text) == _DATE_DIGITS and text.isascii() and text.isdigit()):
        raise _invalid(field, f"must be {_DATE_DIGITS} decimal digits")
    return text


def _name(field: str, name: str) -> str:
    _render(Text(field, _NAME_MAX, upper=False).render, name)
    return name


def _slots(field: str, values: Iterable[int], *, slots: int, number: Digits, empty: str) -> str:
    """Render up to ``slots`` numbers, then ``empty`` for each unused slot."""
    cells = [_render(number.render, value) for value in values]
    if len(cells) > slots:
        raise _invalid(field, f"must hold at most {slots}")
    return "".join(cells) + empty * (slots - len(cells))


def _present(layout: RowLayout, values: Mapping[str, object | None], what: str) -> frozenset[str]:
    """The optional fields the layout carries; each must be set exactly when the layout has it."""
    names = {spec.name for spec in layout.fields}
    for key, value in values.items():
        if (key in names) != (value is not None):
            rule = "required" if key in names else "must be None"
            raise _invalid(f"{what}.{key}", f"{rule} at this firmware level")
    return frozenset(names & values.keys())


def _place(layout: RowLayout, rendered: Mapping[str, str], name: str, kind: RowKind) -> EncodedRow:
    """Lay the rendered fields out at their offsets, unused positions ``-``, then the name and ``0x1E``.

    Raises:
        DMPProtocolError: If the rendered fields do not match the layout's (a layout-table bug).
    """
    chars = [_UNUSED] * layout.length
    if set(rendered) != {spec.name for spec in layout.fields}:
        raise DMPProtocolError(f"{layout.name}: the encoder's fields do not match the layout")
    for spec in layout.fields:
        text = rendered[spec.name]
        if len(text) != spec.width:
            raise DMPProtocolError(f"{layout.name}: {spec.name} rendered to the wrong width")
        chars[spec.start : spec.start + spec.width] = text
    return EncodedRow(kind, "".join(chars) + name + RECORD_END, _ROW_TOKEN)


def _secret(user: UserCode, layout: RowLayout, seed: int) -> str:
    """The obfuscated code, PIN and profile block: ``F``-filled digits, 255 for an empty slot, XOR the keystream."""
    width = next(spec.width for spec in layout.fields if spec.name == "secret")
    code_digits = width - _PIN_DIGITS - _TRIPLET * _PROFILE_SLOTS
    if len(set(user.profiles)) != len(user.profiles):
        raise _invalid("user.profiles", "must not repeat a profile")
    profile = Digits("user.profiles", _TRIPLET, 0, 100)
    clear = (
        _digits("user.code", user.code, code_digits).ljust(code_digits, _FILL)
        + _digits("user.pin", user.pin, _PIN_DIGITS).ljust(_PIN_DIGITS, _FILL)
        + _slots("user.profiles", user.profiles, slots=_PROFILE_SLOTS, number=profile, empty=f"{_NO_PROFILE}")
    )
    return xor_secret_block(clear, seed, hex_pairs=(code_digits + _PIN_DIGITS) // 2)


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
    bits = [int(_render(area.render, number)) - 1 for number in areas]
    if len(set(bits)) != len(bits):
        raise _invalid("areas", "must not repeat an area")
    digits = [sum(0x8 >> (bit % _NIBBLE) for bit in bits if bit // _NIBBLE == digit) for digit in range(_MASK_DIGITS)]
    return "".join(f"{value:X}" for value in digits)


def encode_user_row(user: UserCode, *, level: FirmwareLevel, account: int, key_term: int) -> EncodedRow:
    """Encode one ``!P=`` row: the ``?P=`` layout for ``level``, the secret block obfuscated with the row seed.

    The code (12 digits, 10 below firmware 103) and PIN (6) are ``F``-filled, unused profile slots are 255, and
    all three are XORed with the keystream seeded by the user **number** (``?P=`` > Obfuscation). An empty code,
    PIN and profile list is the delete fill (only :meth:`~pydmp.DMPPanel.delete_user` sends it).

    Args:
        user: The user; it must carry exactly the fields the layout has (``None`` for the others).
        level: The panel's firmware level.
        account: The panel account number.
        key_term: :func:`pydmp.crypto.key_term` of the session's key.

    Returns:
        The row, its name ending in ``0x1E``.

    Raises:
        DMPInvalidParameterError: If a field is out of range: user 1-9999, code and PIN decimal digits within
            their widths, at most 4 distinct profiles 0-100, dates of 6 digits, a name of at most 32 printable
            characters, the level's fields set and no others.
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPProtocolError: If the layout table and the encoder disagree.
    """
    layout = USER_ROWS.select(level)
    number = int(_render(Digits("user.number", 4, 1, 9999).render, user.number))
    flags = {flag: getattr(user, flag) for flag in _FLAGS}
    present = _present(layout, {"start_date": user.start_date, **flags}, "user")
    rendered: dict[str, str] = {
        "number": f"{number:04d}",
        "secret": _secret(user, layout, row_seed(account, number, key_term)),
        "expiration_date": _date("user.expiration_date", user.expiration_date),
        **{flag: _render(Flag(f"user.{flag}").render, flags[flag]) for flag in _FLAGS if flag in present},
    }
    if "start_date" in present:
        rendered["start_date"] = _date("user.start_date", user.start_date)
    return _place(layout, rendered, _name("user.name", user.name), "user")


def encode_profile_row(profile: UserProfile, *, level: FirmwareLevel) -> EncodedRow:
    """Encode one ``!U`` row: the ``?U`` layout for ``level`` (name at 64, 52 or 49).

    Args:
        profile: The profile; it must carry exactly the fields the layout has (``None`` for the others).
        level: The panel's firmware level.

    Returns:
        The row, its name ending in ``0x1E``.

    Raises:
        DMPInvalidParameterError: If a field is out of range: profile 0-100 ("never send above 100"), areas 1-32,
            output group 0-20, menu masks 0-255, at most 8 schedules 1-99 (``00`` is stored as none), re-arm delay
            and audit days 0-999, at most 4 private doors 1-16, a name of at most 32 printable characters, the
            level's fields set and no others.
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPProtocolError: If the layout table and the encoder disagree.
    """
    layout = PROFILE_ROWS.select(level)
    optional = {"inactive_audit_days": profile.inactive_audit_days, "private_doors": profile.private_doors}
    present = _present(layout, optional, "profile")
    if len(profile.menu_options) != _PROFILE_SLOTS:
        raise _invalid("profile.menu_options", "must hold 4 masks")
    menu = Digits("profile.menu_options", 3, 0, 255)
    schedule = Digits("profile.schedules", 2, 1, 99)
    rendered = {
        "number": _render(Digits("profile.number", 3, 0, 100).render, profile.number),
        "arm_disarm_areas": encode_areas_mask(profile.arm_disarm_areas),
        "access_areas": encode_areas_mask(profile.access_areas),
        "output_group": _render(Digits("profile.output_group", 3, 0, 20).render, profile.output_group),
        "menu_options": "".join(f"{int(_render(menu.render, mask)):02X}" for mask in profile.menu_options),
        "schedules": _slots("profile.schedules", profile.schedules, slots=8, number=schedule, empty="--"),
        "rearm_delay": _render(Digits("profile.rearm_delay", 3, 0, 999).render, profile.rearm_delay),
    }
    if "inactive_audit_days" in present:
        audit = Digits("profile.inactive_audit_days", 3, 0, 999)
        rendered["inactive_audit_days"] = _render(audit.render, profile.inactive_audit_days)
    if "private_doors" in present:
        door = Digits("profile.private_doors", 3, 1, _BUS_DOORS)  # "?U": 001-016; wireless 5xx unestablished
        rendered["private_doors"] = _slots(
            "profile.private_doors", profile.private_doors or (), slots=_DOOR_SLOTS, number=door, empty="000"
        )
    return _place(layout, rendered, _name("profile.name", profile.name), "profile")


def _code_value(code: str) -> int | str:
    """The value the panel compares: BCD read as a number (``0123`` = ``123``); a non-decimal code as sent."""
    return int(code) if code.isascii() and code.isdigit() else code


def validate_user_write(user: UserCode, existing: Iterable[UserCode]) -> None:
    """Make the checks the panel skips on a ``!V2`` session (docs/protocol.md "Writes (hazardous)").

    Code: 4-6 decimal digits (so neither the ``AA…`` keep sentinel nor the all-``F`` delete fill is
    representable), not one of the panel's forbidden values, and no other user's code. PIN: empty or 4-6 digits.
    The same user re-writing its own code is allowed.

    Args:
        user: The user about to be written.
        existing: Every user on the panel, freshly read.

    Raises:
        DMPInvalidParameterError: Naming the field and the rule only, never a code, a PIN or another user.
    """
    code, pin = user.code, user.pin
    if not (isinstance(code, str) and code.isascii() and code.isdigit() and len(code) in _CODE_LENGTHS):
        raise _invalid("write_user.code", "must be 4-6 decimal digits")
    if int(code) in _FORBIDDEN_CODES:
        raise _invalid("write_user.code", "is a code the panel forbids")
    if pin and not (isinstance(pin, str) and pin.isascii() and pin.isdigit() and len(pin) in _CODE_LENGTHS):
        raise _invalid("write_user.pin", "must be empty or 4-6 decimal digits")
    if any(other.number != user.number and other.code and _code_value(other.code) == int(code) for other in existing):
        raise _invalid("write_user.code", "already assigned to another user")
