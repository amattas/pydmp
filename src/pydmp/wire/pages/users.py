"""``?P=`` user rows (1.x port; red stub)."""

from ...crypto import row_seed, xor_secret_block
from ...exceptions import DMPInvalidResponseError
from ...model.snapshot import FirmwareLevel
from ...model.users import UserCode


def decode_user_row(row: str, *, level: FirmwareLevel, account: int, key_term: int) -> UserCode:
    """Decode one ``?P=`` row (1.x offsets for every level).

    Raises:
        DMPInvalidResponseError: If the row is malformed.
    """
    del level
    try:
        seed = row_seed(account, int(row[:4]), key_term)
        plain = row[:4] + xor_secret_block(row[4:34], seed, hex_pairs=9) + row[34:]
    except ValueError as exc:
        raise DMPInvalidResponseError("malformed *P= row") from exc
    flags, start, name = plain[44:47], plain[47:53], plain[53:]
    has_tail = len(flags) == 3 and all(c in "YN" for c in flags) and start.isdigit()  # noqa: PLR2004
    triplets = (int(plain[22 + 3 * i : 25 + 3 * i]) for i in range(4))
    return UserCode(
        number=int(plain[:4]),
        code=plain[4:16].split("F", 1)[0],
        pin=plain[16:22].split("F", 1)[0],
        profiles=tuple(p for p in triplets if p != 255),  # noqa: PLR2004
        expiration_date=plain[34:40],
        start_date=start if has_tail else None,
        active=flags[0] == "Y" if has_tail else None,
        send_code_to_locks=None,
        temporary=flags[2] == "Y" if has_tail else None,
        name=name if has_tail else plain[44:],
    )
