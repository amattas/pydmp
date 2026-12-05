from collections.abc import Callable

import pytest

from pydmp.crypto import DMPCrypto
from pydmp.exceptions import DMPInvalidResponseError
from pydmp.model.users import UserCode
from pydmp.wire.pages._legacy import parse_user_codes, parse_user_profiles
from tests.pages import page_payload

_CRYPTO = DMPCrypto(1, "ABCD1234")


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
        parse_user_codes(payload, _CRYPTO)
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
    plain = (
        "0001"
        + "1234FFFFFF00"[:12]
        + "1111FF"
        + "001"
        + "002"
        + "003"
        + "004"
        + "010122"
        + "0900"
        + "USER"
    )
    enc = _CRYPTO.encrypt_string(plain)

    resp = parse_user_codes(page_payload(f"*P={enc}\x1e----", "P="), _CRYPTO)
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
    plain = (
        num
        + code
        + pin
        + p1
        + p2
        + p3
        + p4
        + end_date
        + legacy_exp
        + flags
        + start_date
        + name
    )
    enc = _CRYPTO.encrypt_string(plain)
    resp = parse_user_codes(page_payload(f"*P={enc}\x1e----", "P="), _CRYPTO)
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
    prof = (
        "001"
        + "C3000000"
        + "C3000000"
        + "001"
        + "MENUOPTS"
        + (" " * 16)
        + "005"
        + "ADMIN"
    )
    resp = parse_user_profiles(page_payload(f"*U{prof}\x1e----", "U"))
    assert len(resp.profiles) == 1
    p = resp.profiles[0]
    assert p.number == "001"
    assert p.name.endswith("ADMIN")
