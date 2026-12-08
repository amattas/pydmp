"""``!P=`` user rows: the inverse of the ``?P=`` decoder over the same layouts.

docs/protocol.md "Writes (hazardous)": a row mirrors the read row with the same obfuscation, its name ends in
``0x1E``. Each field is rendered at the ``start``/``width`` of the panel's :class:`~pydmp.wire.layouts.RowLayout`,
so no offset is written here. On a ``!V2`` session the panel skips its own duplicate-code and forbidden-code
checks, so :func:`validate_user_write` makes them. Profile rows are in :mod:`pydmp.wire.encoders.profiles`.
Pure: nothing is logged, and no message carries a code, a PIN or a row, nor chains a cause.
"""

from collections.abc import Iterable
from typing import Final

from ...crypto import row_seed, xor_secret_block
from ...exceptions import DMPInvalidResponseError
from ...model.snapshot import FirmwareLevel
from ...model.users import UserCode
from ..fields import Digits, Flag
from ..layouts import RowLayout
from ..pages.users import USER_ROWS
from ..rows import EncodedRow
from ._rows import invalid, name_text, place, present_fields, render, slot_cells

_PIN_DIGITS: Final = 6
_PROFILE_SLOTS: Final = 4
_NO_PROFILE: Final = 255
_FILL: Final = "F"
_TRIPLET: Final = 3
_DATE_DIGITS: Final = 6
_CODE_LENGTHS: Final = range(4, 7)  # project rule: a user code or PIN is 4-6 digits
_FORBIDDEN_CODES: Final = frozenset({0, 984, 6653, 2313, 8144})  # "Writes": the panel's own forbidden values
_FLAGS: Final = ("active", "send_code_to_locks", "temporary")
_STORED_DIGITS: Final = frozenset("0123456789" + _FILL)  # "?P=": stored codes and PINs are BCD with F fill
_MAX_PROFILE: Final = 100


def _digits(field: str, text: str, width: int) -> str:
    """``text`` if it is at most ``width`` ASCII digits (empty allowed)."""
    if not (isinstance(text, str) and text.isascii() and (text.isdigit() or not text) and len(text) <= width):
        raise invalid(field, f"must be at most {width} decimal digits")
    return text


def _date(field: str, text: object) -> str:
    if not (isinstance(text, str) and len(text) == _DATE_DIGITS and text.isascii() and text.isdigit()):
        raise invalid(field, f"must be {_DATE_DIGITS} decimal digits")
    return text


def _secret(user: UserCode, layout: RowLayout, seed: int) -> str:
    """The obfuscated code, PIN and profile block: ``F``-filled digits, 255 for an empty slot, XOR the keystream."""
    width = next(spec.width for spec in layout.fields if spec.name == "secret")
    code_digits = width - _PIN_DIGITS - _TRIPLET * _PROFILE_SLOTS
    if len(set(user.profiles)) != len(user.profiles):
        raise invalid("user.profiles", "must not repeat a profile")
    profile = Digits("user.profiles", _TRIPLET, 0, 100)
    clear = (
        _digits("user.code", user.code, code_digits).ljust(code_digits, _FILL)
        + _digits("user.pin", user.pin, _PIN_DIGITS).ljust(_PIN_DIGITS, _FILL)
        + slot_cells("user.profiles", user.profiles, slots=_PROFILE_SLOTS, number=profile, empty=f"{_NO_PROFILE}")
    )
    return xor_secret_block(clear, seed, hex_pairs=(code_digits + _PIN_DIGITS) // 2)


def encode_user_row(user: UserCode, *, level: FirmwareLevel, account: int, key_term: int) -> EncodedRow:
    """Encode one ``!P=`` row: the ``?P=`` layout for ``level``, the secret block obfuscated with the row seed.

    The code (12 digits, 10 below firmware 103) and PIN (6) are ``F``-filled, unused profile slots are 255, and
    all three are XORed with the keystream seeded by the user **number** (``?P=`` > Obfuscation). An empty code,
    PIN and profile list is the delete fill (only :meth:`~pydmp.DMPPanel.delete_user` sends it). The panel stores
    ``send_code_to_locks`` only for users 2-20 and only as ``Y`` (docs/protocol.md "Writes"): it is sent as given,
    but for any other user it reads back ``False``, and ``False`` never clears it. The panel also clears
    ``temporary`` when the name is empty or the expiration date's middle 2 digits are ``00``.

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
    number = int(render(Digits("user.number", 4, 1, 9999).render, user.number))
    flags = {flag: getattr(user, flag) for flag in _FLAGS}
    present = present_fields(layout, {"start_date": user.start_date, **flags}, "user")
    rendered: dict[str, str] = {
        "number": f"{number:04d}",
        "secret": _secret(user, layout, row_seed(account, number, key_term)),
        "expiration_date": _date("user.expiration_date", user.expiration_date),
        **{flag: render(Flag(f"user.{flag}").render, flags[flag]) for flag in _FLAGS if flag in present},
    }
    if "start_date" in present:
        rendered["start_date"] = _date("user.start_date", user.start_date)
    return place(layout, rendered, name_text("user.name", user.name), "user")


def _code_value(code: str) -> int:
    """The value the panel compares: BCD with ``F`` digits skipped, as a number (``0123``, ``12F3`` = ``123``)."""
    return int(code.replace(_FILL, "") or "0")  # all F (no code) is 0, a forbidden code no write carries


def require_decoded(users: Iterable[UserCode], caller: str) -> None:
    """Refuse users whose row cannot be a stored record, before anything is encoded from them.

    The panel stores codes and PINs as BCD digits with ``F`` fill and profiles 0-100 (255 is no profile), so an
    ``A``-``E`` digit or a profile 101-254 means the row did not decode: a row seed mismatch (docs/protocol.md
    "?P=" > Obfuscation; short, lowercase and non-hex keys are open item 5 **[bench]**) never makes a row
    unreadable, since XOR output is always hex. Such a row's true code is unknown, and a row encoded with the
    same keystream would store other values than the ones sent.

    Args:
        users: Users decoded from the panel.
        caller: The operation, for the message.

    Raises:
        DMPInvalidResponseError: If any user cannot be a stored record (the message names no user or value).
    """
    for user in users:
        if not (
            _STORED_DIGITS.issuperset(user.code)
            and _STORED_DIGITS.issuperset(user.pin)
            and all(profile <= _MAX_PROFILE for profile in user.profiles)
        ):
            raise DMPInvalidResponseError(
                f"{caller}: a user row did not decode (row seed mismatch?); nothing is written"
            )


def validate_user_write(user: UserCode, existing: Iterable[UserCode]) -> None:
    """Make the checks the panel skips on a ``!V2`` session (docs/protocol.md "Writes (hazardous)").

    Code: 4-6 decimal digits (so neither the ``AA…`` keep sentinel nor the all-``F`` delete fill is
    representable), not one of the panel's forbidden values, and no other user's code. PIN: empty or 4-6 digits.
    The same user re-writing its own code is allowed. A row in ``existing`` that did not decode stops the
    write (:func:`require_decoded`), since its code could be the duplicate.

    Args:
        user: The user about to be written.
        existing: Every user on the panel, freshly read.

    Raises:
        DMPInvalidParameterError: Naming the field and the rule only, never a code, a PIN or another user.
        DMPInvalidResponseError: If a row in ``existing`` did not decode.
    """
    code, pin = user.code, user.pin
    if not (isinstance(code, str) and code.isascii() and code.isdigit() and len(code) in _CODE_LENGTHS):
        raise invalid("write_user.code", "must be 4-6 decimal digits")
    if int(code) in _FORBIDDEN_CODES:
        raise invalid("write_user.code", "is a code the panel forbids")
    if pin and not (isinstance(pin, str) and pin.isascii() and pin.isdigit() and len(pin) in _CODE_LENGTHS):
        raise invalid("write_user.pin", "must be empty or 4-6 decimal digits")
    existing = tuple(existing)
    require_decoded(existing, "write_user")
    if any(other.number != user.number and other.code and _code_value(other.code) == int(code) for other in existing):
        raise invalid("write_user.code", "already assigned to another user")
