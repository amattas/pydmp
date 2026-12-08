"""The fake panel's own ``?P=`` row renderer and obfuscation (docs/protocol.md "``?P=<NNNN>`` user codes").

An independent oracle: it imports nothing from :mod:`pydmp.crypto` or :mod:`pydmp.wire`, and its known-answer
rows (:data:`KAT_ROWS`) are literal strings derived by hand from the reference, so a misreading shared by the
library and this module still fails a known answer.
"""

from dataclasses import dataclass
from typing import Final

from ..model.users import UserCode

_TABLE: Final = "0123456789ABCDEF"
_PROFILE_SLOTS: Final = 4
_NO_PROFILE: Final = 255
_PIN_DIGITS: Final = 6
_NO_DATE: Final = "000000"


def _index(char: str) -> int:
    """``n()``: the position in uppercase ``0123456789ABCDEF``; any other byte reads as ``0xFF``.

    Short, lowercase and non-hex keys are unconfirmed: docs/protocol.md open item 5 **[bench]**.
    """
    for position, candidate in enumerate(_TABLE):
        if char == candidate:
            return position
    return 0xFF


def _key_byte(high: str, low: str) -> int:
    return (_index(high) * 16 + _index(low)) % 256


def seed(account: int, user_number: int, key: str) -> int:
    """The row seed ``((account & 0xFF) + user) ^ h(K0,K1) ^ h(K6,K7)`` mod 256.

    Args:
        account: Panel account number.
        user_number: The row's user number.
        key: The 8-byte key exactly as ``!V2`` sends it.

    Returns:
        The seed.
    """
    return ((account % 256 + user_number) % 256) ^ _key_byte(key[0], key[1]) ^ _key_byte(key[6], key[7])


def stream(start: int, count: int) -> list[int]:
    """The LFSR outputs after ``start``: each step shifts right and feeds bits 0, 2, 3 and 4 back into bit 7.

    Args:
        start: The seed.
        count: Number of outputs.

    Returns:
        The keystream; an all-zero state becomes ``0xFF``.
    """
    out: list[int] = []
    state = start
    for _ in range(count):
        bits = [(state >> position) & 1 for position in range(8)]
        state = state // 2 + 128 * (bits[0] ^ bits[2] ^ bits[3] ^ bits[4])
        state = state or 0xFF
        out.append(state)
    return out


def _flags(user: UserCode, level: int) -> str:
    gated = ((171, user.active), (181, user.send_code_to_locks), (190, user.temporary))
    return "".join("Y" if flag else "N" for above, flag in gated if level > above)


def render_user_row(user: UserCode, *, level: int, account: int, key: str) -> str:
    """Render one ``?P=`` row as the panel sends it, without its ``0x1E``.

    Below firmware 103 the code has 10 digits; flags at 44+ appear above 171, 181 and 190, the start date
    above 190 (docs/protocol.md layout table).

    Args:
        user: The record; an empty code or PIN is all ``F``, missing profile slots are 255, a ``None`` date
            is ``000000``.
        level: The panel's firmware level.
        account: Panel account number.
        key: The 8-byte key exactly as ``!V2`` sends it.

    Returns:
        The row text.
    """
    code_digits = 10 if level < 103 else 12  # noqa: PLR2004 - the reference's firmware gate
    clear = (user.code.ljust(code_digits, "F") + user.pin.ljust(_PIN_DIGITS, "F")).upper()
    secret = [int(clear[i : i + 2], 16) for i in range(0, len(clear), 2)]
    profiles = (*user.profiles, *(_NO_PROFILE,) * (_PROFILE_SLOTS - len(user.profiles)))
    keys = stream(seed(account, user.number, key), len(secret) + _PROFILE_SLOTS)
    text = "".join(f"{value ^ mask:02X}" for value, mask in zip(secret, keys, strict=False))
    text += "".join(f"{(value % 256) ^ mask:03d}" for value, mask in zip(profiles, keys[len(secret) :], strict=True))
    start = (user.start_date or _NO_DATE) if level > 190 else ""  # noqa: PLR2004 - the reference's gate
    expiration = user.expiration_date or _NO_DATE
    return f"{user.number:04d}{text}{expiration}----{_flags(user, level)}{start}{user.name}"


def read_user_row(row: str, *, level: int, account: int, key: str) -> UserCode:
    """Read one ``!P=`` row (without its ``0x1E``): the inverse of :func:`render_user_row`.

    Args:
        row: The row as the client sent it.
        level: The panel's firmware level.
        account: Panel account number.
        key: The 8-byte key exactly as ``!V2`` sends it.

    Returns:
        The record; ``F`` digits are stripped from code and PIN, 255 profile slots dropped.

    Raises:
        ValueError: If a field does not fit the layout (the client sent a row the panel would misparse).
    """
    code_digits = 10 if level < 103 else 12  # noqa: PLR2004 - the reference's firmware gate
    pairs = (code_digits + _PIN_DIGITS) // 2
    number = int(row[:4]) if row[:4].isdigit() else -1
    if number < 0:
        raise ValueError("user number is not 4 digits")
    keys = stream(seed(account, number, key), pairs + _PROFILE_SLOTS)
    secret = [int(row[4 + 2 * i : 6 + 2 * i], 16) ^ keys[i] for i in range(pairs)]
    base = 4 + 2 * pairs
    triplets = [int(row[base + 3 * i : base + 3 * i + 3]) ^ keys[pairs + i] for i in range(_PROFILE_SLOTS)]
    clear = "".join(f"{value:02X}" for value in secret)
    at = base + 3 * _PROFILE_SLOTS
    expiration, pad = row[at : at + 6], row[at + 6 : at + 10]
    gates = [above for above in (171, 181, 190) if level > above]
    flags = row[at + 10 : at + 10 + len(gates)]
    at += 10 + len(gates)
    start = row[at : at + 6] if level > 190 else None  # noqa: PLR2004 - the reference's gate
    at += 6 if start is not None else 0
    dates = expiration + (start or "")
    if pad != "----" or not set(flags) <= {"Y", "N"} or not dates.isdigit() or len(row) < at:
        raise ValueError("flags, dates or pad do not fit the layout")
    active, locks, temporary = (*(flag == "Y" for flag in flags), None, None, None)[:3]
    return UserCode(
        number=number,
        code=clear[:code_digits].rstrip("F"),
        pin=clear[code_digits:].rstrip("F"),
        profiles=tuple(profile for profile in triplets if profile != _NO_PROFILE),
        expiration_date=expiration,
        start_date=start,
        active=active,
        send_code_to_locks=locks,
        temporary=temporary,
        name=row[at:],
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class KnownAnswer:
    """One hand-derived ``?P=`` row.

    Attributes:
        user: The record the row decodes to.
        level: Firmware level.
        account: Panel account number.
        key: The 8-byte key as sent.
        row: The literal wire row (without ``0x1E``).
    """

    user: UserCode
    level: int
    account: int
    key: str
    row: str


# Provenance, by hand from docs/protocol.md "?P=<NNNN> user codes" (never by running this module or
# pydmp.crypto). Step: s' = (s >> 1) | (((s ^ s>>2 ^ s>>3 ^ s>>4) & 1) << 7), 0 -> 0xFF; the first keystream byte
# is one step after the seed. Code and PIN: byte ^ ks as 2 hex digits; profiles: (p & 0xFF) ^ ks as %03d.
#
# Row 1: account 1, user 0255, blank key (8 spaces: h = 0xEF ^ 0xEF = 0). Seed = (1 + 255) mod 256 = 0x00.
#   ks: 00 -> FF (zero rule), 7F, 3F, 1F, 0F, 87 (0x0F: bits 0,2,3 set, 4 clear -> fb 1), 43, A1, D0, E8, F4, 7A,
#   3D.
#   code 12 34 56 FF FF FF ^ FF 7F 3F 1F 0F 87 = ED 4B 69 E0 F0 78; PIN 78 90 FF ^ 43 A1 D0 = 3B 31 2F;
#   profiles 1, 2, 255, 255 ^ E8 F4 7A 3D = 233 246 133 194. v213 tail: 311225 ---- Y N Y 010125 JANE DOE.
# Row 2: account 1, user 0001, key ABCD1234 (h(A,B) ^ h(3,4) = 0xAB ^ 0x34 = 0x9F). Seed = 2 ^ 0x9F = 0x9D.
#   ks: 4E, 27, 13, 09, 04, 82, 41, A0, 50, A8, D4, 6A, B5.
#   code 86 42 FF FF FF FF ^ 4E 27 13 09 04 82 = C8 65 EC F6 FB 7D; PIN FF FF FF ^ 41 A0 50 = BE 5F AF;
#   profiles 3, 255, 255, 255 ^ A8 D4 6A B5 = 171 043 149 074. v213 tail: 000000 ---- N N N 000000 TEST.
# Rows 3 and 4: account 1, user 0009, key ABCD1234. Seed = 10 ^ 0x9F = 0x95.
#   ks: CA, E5, 72, B9, DC, EE, 77, BB, DD, 6E, 37, 9B, CD.
#   Row 3 (v190: 12-digit code, flags at 44-45 only, no start date): code 24 68 FF FF FF FF ^ CA E5 72 B9 DC EE =
#   EE 8D 8D 46 23 11; PIN FF FF FF ^ 77 BB DD = 88 44 22; profiles 7, 255, 255, 255 ^ 6E 37 9B CD =
#   105 200 100 050. Tail: 010203 ---- Y Y V190. Offset 40 is the v213 emitter's ---- pad; whether v182-190 sends
#   an expire time there is unconfirmed, open item 5 **[bench]** (the decoder never reads it).
#   Row 4 (v102: 10-digit code, so 5 + 3 secret bytes and profiles on ks[8..11]; no flags): code 12 34 56 78 90 ^
#   CA E5 72 B9 DC = D8 D1 24 C1 4C; PIN FF FF FF ^ EE 77 BB = 11 88 44; profiles 7, 255, 255, 255 ^ DD 6E 37 9B =
#   218 145 200 100; expiration at 32, name at 42. Tail: 010203 ---- V102.
KAT_ROWS: Final = (
    KnownAnswer(
        user=UserCode(
            number=255,
            code="123456",
            pin="7890",
            profiles=(1, 2),
            expiration_date="311225",
            start_date="010125",
            active=True,
            send_code_to_locks=False,
            temporary=True,
            name="JANE DOE",
        ),
        level=213,
        account=1,
        key="        ",
        row="0255ED4B69E0F0783B312F233246133194311225----YNY010125JANE DOE",
    ),
    KnownAnswer(
        user=UserCode(
            number=1,
            code="8642",
            pin="",
            profiles=(3,),
            expiration_date="000000",
            start_date="000000",
            active=False,
            send_code_to_locks=False,
            temporary=False,
            name="TEST",
        ),
        level=213,
        account=1,
        key="ABCD1234",
        row="0001C865ECF6FB7DBE5FAF171043149074000000----NNN000000TEST",
    ),
    KnownAnswer(
        user=UserCode(
            number=9,
            code="2468",
            pin="",
            profiles=(7,),
            expiration_date="010203",
            start_date=None,
            active=True,
            send_code_to_locks=True,
            temporary=None,
            name="V190",
        ),
        level=190,
        account=1,
        key="ABCD1234",
        row="0009EE8D8D462311884422105200100050010203----YYV190",
    ),
    KnownAnswer(
        user=UserCode(
            number=9,
            code="1234567890",
            pin="",
            profiles=(7,),
            expiration_date="010203",
            start_date=None,
            active=None,
            send_code_to_locks=None,
            temporary=None,
            name="V102",
        ),
        level=102,
        account=1,
        key="ABCD1234",
        row="0009D8D124C14C118844218145200100010203----V102",
    ),
)
"""Hand-derived rows: seed 0 (the zero rule) with a blank key, the ``ABCD1234`` key, and two older layouts (v190
flags, v102 10-digit code)."""
