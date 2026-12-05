import traceback
from collections.abc import Callable

import pytest

from pydmp.crypto import key_term, row_seed, xor_secret_block
from pydmp.exceptions import DMPInvalidResponseError
from pydmp.model.snapshot import FirmwareLevel
from pydmp.model.users import UserCode
from pydmp.testing.obfuscation import KAT_ROWS, render_user_row
from pydmp.wire.pages._legacy import parse_user_codes, parse_user_profiles
from pydmp.wire.pages.users import decode_user_row
from tests.pages import page_payload

_TERM = key_term("ABCD1234")


def _obfuscate(plain: str) -> str:
    return plain[:4] + xor_secret_block(plain[4:34], row_seed(1, int(plain[:4]), _TERM), hex_pairs=9) + plain[34:]


@pytest.mark.parametrize(
    "bad_item",
    [
        "ABCD",  # first 4 chars non-numeric -> int() in seed generation fails
        "0000GG",  # hex-position bytes non-hex -> int(..., 16) fails
    ],
)
def test_decode_user_codes_malformed_raises_invalid_response(bad_item: str) -> None:
    payload = page_payload(f"*P={bad_item}\x1e----", "P=")
    with pytest.raises(DMPInvalidResponseError) as caught:
        parse_user_codes(payload, 1, _TERM)
    # The obfuscated row must not reach the message (it is logged and shown to users): a fixed text.
    assert str(caught.value) == "malformed *P= row at offset 0"
    assert caught.value.__cause__ is None


@pytest.mark.parametrize(
    "render",
    [
        pytest.param(repr, id="repr"),
        pytest.param(lambda user: repr(user.to_dict()), id="to_dict-default"),
        pytest.param(
            lambda user: repr(user.redacted().to_dict(include_secrets=True)),
            id="redacted",
        ),
    ],
)
def test_usercode_repr_hides_code_and_pin(render: Callable[[UserCode], str]) -> None:
    user = UserCode(
        number=7,
        code="481516",
        pin="234233",
        profiles=(1, 2),
        expiration_date="311225",
        start_date=None,
        active=True,
        send_code_to_locks=False,
        temporary=None,
        name="USER",
    )
    text = render(user)
    assert "481516" not in text
    assert "234233" not in text
    # Non-secret fields still present.
    assert "USER" in text
    assert "311225" in text


def test_decode_user_codes_single_entry() -> None:
    # Build a plaintext user record and encrypt it, then wrap as *P=

    # number(4)=0001, code(12)=1234FFFF0000, pin(6)=1111FF, P1..P4=001,002,003,004,
    # temp(6)=010122, exp(4)=0900, name='USER'
    plain = "0001" + "1234FFFFFF00"[:12] + "1111FF" + "001" + "002" + "003" + "004" + "010122" + "0900" + "USER"
    enc = _obfuscate(plain)

    resp = parse_user_codes(page_payload(f"*P={enc}\x1e----", "P="), 1, _TERM)
    assert len(resp.users) == 1
    u = resp.users[0]
    assert u.number == "0001"
    assert u.code.startswith("1234")
    assert u.pin.startswith("1111")
    assert u.profiles[0] == "001"
    assert u.name == "USER"
    # No flags/start_date in tail -> derived fields are None
    assert u.flags is None
    assert u.active is None
    assert u.temporary is None


def test_decode_user_codes_with_flags_and_dates() -> None:
    # Build record with flags (Y/N/Y), start_date and name in tail
    num = "0002"
    code = "5678FFFFFF00"[:12]
    pin = "2222FF"
    p1, p2, p3, p4 = "001", "002", "003", "004"
    end_date = "310725"  # DDMMYY
    legacy_exp = "0900"
    flags = "YNY"  # active=True, temporary=True
    start_date = "010125"
    name = "JDOE"
    plain = num + code + pin + p1 + p2 + p3 + p4 + end_date + legacy_exp + flags + start_date + name
    enc = _obfuscate(plain)
    resp = parse_user_codes(page_payload(f"*P={enc}\x1e----", "P="), 1, _TERM)
    assert len(resp.users) == 1
    u = resp.users[0]
    assert u.number == num
    assert u.flags == flags
    assert u.start_date == start_date
    assert u.end_date == end_date
    assert u.active is True
    assert u.temporary is True


def test_decode_user_profiles_single_entry() -> None:
    # Minimal profile: number 001, masks, output group, menu, rearm, name
    prof = "001" + "C3000000" + "C3000000" + "001" + "MENUOPTS" + (" " * 16) + "005" + "ADMIN"
    resp = parse_user_profiles(page_payload(f"*U{prof}\x1e----", "U"))
    assert len(resp.profiles) == 1
    p = resp.profiles[0]
    assert p.number == "001"
    assert p.name.endswith("ADMIN")


_KAT_BLANK, _KAT_ABCD = KAT_ROWS
_ACCOUNT = 1


def _user(number: int, code: str, *, flags: tuple[bool | None, ...], start: str | None, name: str) -> UserCode:
    active, locks, temporary = flags
    return UserCode(
        number=number,
        code=code,
        pin="",
        profiles=(7,),
        expiration_date="010203",
        start_date=start,
        active=active,
        send_code_to_locks=locks,
        temporary=temporary,
        name=name,
    )


def _oracle_row(row_id: str, level: int, user: UserCode) -> object:
    row = render_user_row(user, level=level, account=_ACCOUNT, key="ABCD1234")
    return pytest.param(row, level, "ABCD1234", user, id=row_id)


@pytest.mark.parametrize(
    ("row", "level", "key", "expected"),
    [
        # Hand-derived known answers (provenance in pydmp.testing.obfuscation): seed 0, then the ABCD1234 key.
        pytest.param(_KAT_BLANK.row, 213, _KAT_BLANK.key, _KAT_BLANK.user, id="kat-blank-seed0-v213"),
        pytest.param(_KAT_ABCD.row, 213, _KAT_ABCD.key, _KAT_ABCD.user, id="kat-ABCD1234-v213"),
        # Writes: code and PIN all F, profiles 255 and a blank name is the deleted record.
        _oracle_row(
            "deleted-row",
            213,
            UserCode(
                number=42,
                code="",
                pin="",
                profiles=(),
                expiration_date="000000",
                start_date="000000",
                active=False,
                send_code_to_locks=False,
                temporary=False,
                name="",
            ),
        ),
        # Layout table: older levels drop the start date, then the flags one by one; below 103 the code has 10.
        _oracle_row("v190-two-flags", 190, _user(9, "2468", flags=(True, True, None), start=None, name="V190")),
        _oracle_row("v181-one-flag", 181, _user(9, "2468", flags=(True, None, None), start=None, name="V181")),
        _oracle_row("v171-no-flags", 171, _user(9, "2468", flags=(None, None, None), start=None, name="V171")),
        _oracle_row("v102-code10", 102, _user(9, "1234567890", flags=(None, None, None), start=None, name="V102")),
    ],
)
def test_decode_user_row(row: str, level: int, key: str, expected: UserCode) -> None:
    decoded = decode_user_row(row, level=FirmwareLevel(level), account=_ACCOUNT, key_term=key_term(key))
    assert decoded == expected
    assert render_user_row(expected, level=level, account=_ACCOUNT, key=key) == row  # the oracle agrees


def _decode_user(row: str) -> object:
    return decode_user_row(row, level=FirmwareLevel(213), account=_ACCOUNT, key_term=key_term(_KAT_ABCD.key))


@pytest.mark.parametrize(
    ("decode", "row"),
    [
        pytest.param(_decode_user, "0001G" + _KAT_ABCD.row[5:], id="non-hex-code"),
        pytest.param(_decode_user, _KAT_ABCD.row[:30], id="short-row"),
        pytest.param(_decode_user, "00A1" + _KAT_ABCD.row[4:], id="non-digit-number"),
    ],
)
def test_malformed_rows_raise(decode: Callable[[str], object], row: str) -> None:
    with pytest.raises(DMPInvalidResponseError) as caught:
        decode(row)
    # Rows carry obfuscated secrets: neither the message nor a chained cause may show any of the row.
    shown = "".join(traceback.format_exception(caught.value))
    assert caught.value.__cause__ is None
    assert row[4:16] not in shown
    assert row not in str(caught.value)
