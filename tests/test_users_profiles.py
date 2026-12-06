import functools
import logging
import traceback
from collections.abc import Callable
from dataclasses import replace

import pytest

from pydmp.crypto import key_term
from pydmp.exceptions import DMPInvalidResponseError
from pydmp.model.snapshot import FirmwareLevel
from pydmp.model.users import UserCode, UserProfile
from pydmp.testing.obfuscation import KAT_ROWS, KnownAnswer, render_user_row
from pydmp.wire.layouts import NumberedPage
from pydmp.wire.pages.profiles import decode_profile_page, decode_profile_row
from pydmp.wire.pages.users import decode_user_page, decode_user_row
from pydmp.wire.replies import Data
from tests.pages import page_payload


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


_KAT_BLANK, _KAT_ABCD, _KAT_V190, _KAT_V102 = KAT_ROWS
_ACCOUNT = 1


def _user(
    number: int,
    code: str,
    *,
    flags: tuple[bool | None, ...],
    start: str | None,
    name: str,
) -> UserCode:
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


def _kat(row_id: str, known: KnownAnswer) -> object:
    return pytest.param(known.row, known.level, known.key, known.user, id=row_id)


@pytest.mark.parametrize(
    ("row", "level", "key", "expected"),
    [
        # Every row is a literal derived by hand from docs/protocol.md (provenance next to KAT_ROWS in
        # pydmp.testing.obfuscation), never rendered by the oracle, so a misreading the decoder and the oracle
        # share still fails here.
        _kat("kat-blank-seed0-v213", _KAT_BLANK),
        _kat("kat-ABCD1234-v213", _KAT_ABCD),
        # Writes: code and PIN all F, profiles 255 and a blank name is the deleted record. User 0042, key
        # ABCD1234: seed 43 ^ 0x9F = 0xB4, ks 5A 2D 96 4B 25 12 89 44 A2 51 28 94 4A.
        pytest.param(
            "0042A5D269B4DAED76BB5D174215107181000000----NNN000000",
            213,
            "ABCD1234",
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
            id="deleted-row",
        ),
        # Layout table: older levels drop the start date, then the flags one by one; below 103 the code has 10.
        # v181 and v171 are the v190 known answer (user 9) with one and no flag. Offset 40 is ---- as the v213
        # emitter sends it; an expire time there on v182-190 is unconfirmed, open item 5 [bench] (never decoded).
        _kat("v190-two-flags", _KAT_V190),
        pytest.param(
            "0009EE8D8D462311884422105200100050010203----YV181",
            181,
            "ABCD1234",
            _user(9, "2468", flags=(True, None, None), start=None, name="V181"),
            id="v181-one-flag",
        ),
        pytest.param(
            "0009EE8D8D462311884422105200100050010203----V171",
            171,
            "ABCD1234",
            _user(9, "2468", flags=(None, None, None), start=None, name="V171"),
            id="v171-no-flags",
        ),
        _kat("v102-code10", _KAT_V102),
    ],
)
def test_decode_user_row(row: str, level: int, key: str, expected: UserCode) -> None:
    decoded = decode_user_row(row, level=FirmwareLevel(level), account=_ACCOUNT, key_term=key_term(key))
    assert decoded == expected
    assert render_user_row(expected, level=level, account=_ACCOUNT, key=key) == row  # the oracle agrees


def _decode_user(row: str) -> object:
    return decode_user_row(
        row,
        level=FirmwareLevel(213),
        account=_ACCOUNT,
        key_term=key_term(_KAT_ABCD.key),
    )


def _decode_profile(row: str) -> object:
    return decode_profile_row(row, level=FirmwareLevel(213))


@pytest.mark.parametrize(
    ("decode", "row"),
    [
        pytest.param(_decode_user, "0001G" + _KAT_ABCD.row[5:], id="non-hex-code"),
        pytest.param(_decode_user, _KAT_ABCD.row[:30], id="short-row"),
        pytest.param(_decode_user, "00A1" + _KAT_ABCD.row[4:], id="non-digit-number"),
        pytest.param(
            _decode_profile,
            "005G8000001" + "0" * 22 + "-" * 16 + "0" * 18 + "BAD",
            id="non-hex-mask",
        ),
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


_PROFILE = UserProfile(
    number=0,
    arm_disarm_areas=(1,),
    access_areas=(),
    output_group=0,
    menu_options=(0, 0, 0, 0),
    schedules=(),
    rearm_delay=0,
    inactive_audit_days=None,
    private_doors=None,
    name="",
)
_profile = functools.partial(replace, _PROFILE)


# docs/protocol.md "?U<NNN> profiles": number(3), arm/disarm mask(8), access mask(8), output group(3), menu
# options(8), schedules(16), re-arm delay(3), audit days(3, > 171), private doors(12, > 201), name.
@pytest.mark.parametrize(
    ("row", "level", "expected"),
    [
        pytest.param(
            "001" + "80000000" + "00000000" + "003" + "0A1B2C3D" + "01--02--------08" + "005" + "030" + "001002000004"
            "ADMIN",
            213,
            _profile(
                number=1,
                name="ADMIN",
                output_group=3,
                menu_options=(0x0A, 0x1B, 0x2C, 0x3D),
                schedules=(1, 2, 8),
                rearm_delay=5,
                inactive_audit_days=30,
                private_doors=(1, 2, 4),
            ),
            id="v213-name64",
        ),
        pytest.param(
            "002" + "80000000" + "00000000" + "000" + "00000000" + "-" * 16 + "000" + "014" + "NIGHT",
            190,
            _profile(number=2, name="NIGHT", inactive_audit_days=14),
            id="v190-name52",
        ),
        pytest.param(
            "003" + "80000000" + "00000000" + "000" + "00000000" + "-" * 16 + "010" + "GUEST",
            171,
            _profile(number=3, name="GUEST", rearm_delay=10),
            id="v171-name49",
        ),
        # Masks: least-significant nibble first, bits reversed in each nibble: C8000001 = areas 1, 2, 5, 32;
        # 0F000000 = areas 5-8.
        pytest.param(
            "004" + "C8000001" + "0F000000" + "000" + "00000000" + "-" * 16 + "000" + "000" + "000000000000" + "MASKS",
            213,
            _profile(
                number=4,
                name="MASKS",
                arm_disarm_areas=(1, 2, 5, 32),
                access_areas=(5, 6, 7, 8),
                inactive_audit_days=0,
                private_doors=(),
            ),
            id="masks-1-2-5-32",
        ),
        # Profile 000 is always listed; its record is all zero [F]. A zero schedule byte prints "00" (only > 99
        # leaves "--"), so the eight cells are schedule 0. A zero door byte prints "001" (0x60 -> 000, v <= 15 ->
        # v + 1), so above level 201 its doors are device 1 four times.
        pytest.param(
            "000" + "0" * 49 + "001001001001",
            213,
            _profile(arm_disarm_areas=(), schedules=(0,) * 8, inactive_audit_days=0, private_doors=(1, 1, 1, 1)),
            id="profile-000-zero-record",
        ),
    ],
)
def test_decode_profile_row(row: str, level: int, expected: UserProfile) -> None:
    assert decode_profile_row(row, level=FirmwareLevel(level)) == expected


_MASKS_ROW = "004" + "C8000001" + "0F000000" + "000" + "00000000" + "-" * 16 + "000" + "000" + "000000000000" + "MASKS"
_USER_NINE = _user(9, "2468", flags=(True, True, True), start="010125", name="NINE")


def _user_page(data: Data) -> NumberedPage[UserCode]:
    return decode_user_page(data, level=FirmwareLevel(213), account=_ACCOUNT, key_term=key_term(_KAT_ABCD.key))


def _profile_page(data: Data) -> NumberedPage[UserProfile]:
    return decode_profile_page(data, level=FirmwareLevel(213))


# Reply "- tail" and "?P=": "*P=" + 0..2 rows + "----", where "----" is fill on every reply, never "more".
@pytest.mark.parametrize(
    ("decode", "body", "expected"),
    [
        pytest.param(_user_page, "*P=----", NumberedPage(records=(), last_number=None), id="p-empty"),
        pytest.param(
            _user_page,
            "*P="
            + _KAT_ABCD.row
            + "\x1e"
            + render_user_row(_USER_NINE, level=213, account=1, key="ABCD1234")
            + "\x1e----",
            NumberedPage(records=(_KAT_ABCD.user, _USER_NINE), last_number=9),
            id="p-two-rows",
        ),
        # A malformed last row is counted, and its clear number still advances the pager.
        pytest.param(
            _profile_page,
            "*U" + _MASKS_ROW + "\x1e" + "005G" + _MASKS_ROW[4:] + "\x1e----",
            NumberedPage(records=(decode_profile_row(_MASKS_ROW, level=FirmwareLevel(213)),), last_number=5, skipped=1),
            id="u-bad-row-skipped",
        ),
    ],
)
def test_decode_numbered_page(
    caplog: pytest.LogCaptureFixture, decode: Callable[[Data], object], body: str, expected: object
) -> None:
    caplog.set_level(logging.DEBUG)
    root = "P=" if body.startswith("*P=") else "U"
    assert decode(Data(root, page_payload(body, root))) == expected
    assert caplog.records == []  # page decoders are pure: the panel logs the count
