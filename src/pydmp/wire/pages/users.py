"""``?P=`` user rows by firmware level (docs/protocol.md "``?P=<NNNN>`` user codes").

The row's fixed part depends on the panel's firmware level (:data:`USER_ROWS`); its code, PIN and profiles are
deobfuscated with the row's seed (:mod:`pydmp.crypto`). Pure: nothing is logged, and an error names the field
and the clear user number only, never row text, and chains no cause.
"""

from collections.abc import Mapping
from typing import Final

from ...crypto import row_seed, xor_secret_block
from ...exceptions import DMPInvalidResponseError
from ...model.snapshot import FirmwareLevel
from ...model.users import UserCode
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

_PIN_DIGITS: Final = 6
_PROFILE_DIGITS: Final = 12
_TRIPLET: Final = 3
_NO_PROFILE: Final = 255
_FILL: Final = "F"
_FLAGS: Final = (("active", 44), ("send_code_to_locks", 45), ("temporary", 46))
_YES_NO: Final[Mapping[str, bool]] = {"Y": True, "N": False}


def _layout(length: int, *, code_digits: int, flags: int, start: bool) -> RowLayout:
    """The ``?P=`` row shape: number, secret block, expiration, ``----``, ``flags`` flags, optional start date."""
    secret = code_digits + _PIN_DIGITS + _PROFILE_DIGITS
    expiration = 4 + secret
    fields = (
        FieldSpec(name="number", start=0, width=4),
        FieldSpec(name="secret", start=4, width=secret),
        FieldSpec(name="expiration_date", start=expiration, width=6),
        *(FieldSpec(name=name, start=at, width=1) for name, at in _FLAGS[:flags]),
        *((FieldSpec(name="start_date", start=47, width=6),) if start else ()),
    )
    return RowLayout(name=f"user_codes_{length}", length=length, fields=fields, named=True)


USER_ROWS: Final = LayoutTable(
    name="user_codes",
    entries=(
        (range(103), _layout(42, code_digits=10, flags=0, start=False)),
        (range(103, 172), _layout(44, code_digits=12, flags=0, start=False)),
        (range(172, 182), _layout(45, code_digits=12, flags=1, start=False)),
        (range(182, 191), _layout(46, code_digits=12, flags=2, start=False)),
        (range(191, NEWEST_VERIFIED_LEVEL + 1), _layout(53, code_digits=12, flags=3, start=True)),
    ),
    build=dict[str, str],
)
"""``?P=`` row layouts: the code has 10 digits below 103; flags appear above 171, 181 and 190; start date above 190."""


def _malformed(number: int | None, field: str) -> DMPInvalidResponseError:
    row = "*P= row" if number is None else f"*P= row {number:04d}"
    return DMPInvalidResponseError(f"{row}: malformed {field}")


def _digits(text: str, number: int | None, field: str) -> str:
    if not (text.isascii() and text.isdigit()):
        raise _malformed(number, field)
    return text


def _flag(fields: Mapping[str, str], number: int, field: str) -> bool | None:
    if field not in fields:
        return None
    if (value := _YES_NO.get(fields[field])) is None:
        raise _malformed(number, field)
    return value


def _secrets(secret: str, seed: int) -> tuple[str, str, tuple[int, ...]]:
    """Deobfuscate the secret block into code, PIN and the assigned profiles.

    Raises:
        ValueError: If a hex pair or triplet is malformed.
    """
    code_digits = len(secret) - _PIN_DIGITS - _PROFILE_DIGITS
    clear = xor_secret_block(secret, seed, hex_pairs=(code_digits + _PIN_DIGITS) // 2)
    pin_end = code_digits + _PIN_DIGITS
    triplets = (int(clear[at : at + _TRIPLET]) for at in range(pin_end, len(clear), _TRIPLET))
    profiles = tuple(profile for profile in triplets if profile != _NO_PROFILE)
    return (
        clear[:code_digits].rstrip(_FILL),
        clear[code_digits:pin_end].rstrip(_FILL),
        profiles,
    )


def _user(fields: Mapping[str, str], account: int, key_term: int) -> UserCode:
    number = int(_digits(fields["number"], None, "number"))
    try:
        code, pin, profiles = _secrets(fields["secret"], row_seed(account, number, key_term))
    except ValueError:
        raise _malformed(number, "code, PIN or profiles") from None
    start = fields.get("start_date")
    return UserCode(
        number=number,
        code=code,
        pin=pin,
        profiles=profiles,
        expiration_date=_digits(fields["expiration_date"], number, "expiration date"),
        start_date=None if start is None else _digits(start, number, "start date"),
        active=_flag(fields, number, "active"),
        send_code_to_locks=_flag(fields, number, "send_code_to_locks"),
        temporary=_flag(fields, number, "temporary"),
        name=fields["name"],
    )


def decode_user_row(row: str, *, level: FirmwareLevel, account: int, key_term: int) -> UserCode:
    """Decode one ``?P=`` row (without its ``0x1E``).

    Args:
        row: The row as sent.
        level: The panel's firmware level, which selects the layout.
        account: The panel account number.
        key_term: :func:`pydmp.crypto.key_term` of the session's key.

    Returns:
        The user record.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the row is shorter than its layout or a field is malformed; the message
            names the field and the user number only, and no cause is chained.
    """
    return _user(USER_ROWS.decode(row, level), account, key_term)


def decode_user_page(data: Data, *, level: FirmwareLevel, account: int, key_term: int) -> NumberedPage[UserCode]:
    """Decode one ``*P=`` reply: 0-2 rows and the ``----`` fill.

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout (once per page).
        account: The panel account number.
        key_term: :func:`pydmp.crypto.key_term` of the session's key.

    Returns:
        The page; a malformed row is counted in ``skipped`` and its number still sets ``last_number``.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not a ``*P=`` page ending in ``----``.
    """
    layout = USER_ROWS.select(level)
    return decode_numbered_page(
        data,
        "P=",
        number_width=4,
        decode=lambda row: _user(decode_fixed_row(row, layout), account, key_term),
    )
