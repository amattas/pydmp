import asyncio
import contextlib
import functools
import hmac
import logging
import os
import secrets
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from pydmp import DMPPanel
from pydmp.crypto import key_term
from pydmp.exceptions import DMPConnectionError, DMPInvalidParameterError, DMPInvalidResponseError, DMPTimeoutError
from pydmp.model.snapshot import FirmwareLevel
from pydmp.model.users import UserCode, UserProfile
from pydmp.session.session import Session
from pydmp.testing import FakePanel
from pydmp.testing.obfuscation import KAT_ROWS, KnownAnswer, render_user_row
from pydmp.testing.scenario import DEFAULT_PROFILES, TEST_USER, Scenario
from pydmp.wire.encoders.profiles import encode_profile_row
from pydmp.wire.encoders.users import encode_user_row
from pydmp.wire.layouts import NumberedPage
from pydmp.wire.pages.profiles import PROFILE_ROWS, decode_profile_page, decode_profile_row
from pydmp.wire.pages.users import USER_ROWS, decode_user_page, decode_user_row
from pydmp.wire.replies import Data
from tests.bench import BENCH_ENV, PanelTarget, select_bench_target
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
    # Writes: "!P=" rows mirror the read row with the same obfuscation; each name ends in 0x1E.
    encoded = encode_user_row(expected, level=FirmwareLevel(level), account=_ACCOUNT, key_term=key_term(key))
    assert encoded.text == row + "\x1e"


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
# options(8), schedules(16), re-arm delay(3), audit days(3, > 171), private doors(12, > 201), name. The "!U"
# row a profile encodes to is the read row ("Writes"), with empty schedule and door slots packed last.
@pytest.mark.parametrize(
    ("row", "level", "expected", "written"),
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
            "001" + "80000000" + "00000000" + "003" + "0A1B2C3D" + "010208" + "-" * 10 + "005" + "030" + "001002004000"
            "ADMIN",
            id="v213-name64",
        ),
        pytest.param(
            "002" + "80000000" + "00000000" + "000" + "00000000" + "-" * 16 + "000" + "014" + "NIGHT",
            190,
            _profile(number=2, name="NIGHT", inactive_audit_days=14),
            None,
            id="v190-name52",
        ),
        pytest.param(
            "003" + "80000000" + "00000000" + "000" + "00000000" + "-" * 16 + "010" + "GUEST",
            171,
            _profile(number=3, name="GUEST", rearm_delay=10),
            None,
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
            None,
            id="masks-1-2-5-32",
        ),
        # Profile 000 is always listed; its record is all zero [F]. A zero schedule byte prints "00" (only > 99
        # leaves "--"), so the eight cells are schedule 0. A zero door byte prints "001" (0x60 -> 000, v <= 15 ->
        # v + 1), so above level 201 its doors are device 1 four times.
        pytest.param(
            "000" + "0" * 49 + "001001001001",
            213,
            _profile(arm_disarm_areas=(), schedules=(0,) * 8, inactive_audit_days=0, private_doors=(1, 1, 1, 1)),
            None,
            id="profile-000-zero-record",
        ),
    ],
)
def test_decode_profile_row(row: str, level: int, expected: UserProfile, written: str | None) -> None:
    assert decode_profile_row(row, level=FirmwareLevel(level)) == expected
    if expected.number:  # profile 000 is never written (test_allowlist "write-profile-0")
        assert encode_profile_row(expected, level=FirmwareLevel(level)).text == (written or row) + "\x1e"


_NAMES = st.text(st.characters(min_codepoint=0x20, max_codepoint=0x7E), max_size=32)
_DATES = st.text("0123456789", min_size=6, max_size=6)


@st.composite
def _user_case(draw: st.DrawFn) -> tuple[FirmwareLevel, int, int, UserCode]:
    levels, layout = draw(st.sampled_from(USER_ROWS.entries))
    names = {spec.name for spec in layout.fields}
    code_digits = 10 if layout.length == 42 else 12

    def gated[T](name: str, values: st.SearchStrategy[T]) -> T | None:
        return draw(values) if name in names else None

    user = UserCode(
        number=draw(st.integers(1, 9999)),
        code=draw(st.text("0123456789", max_size=code_digits)),
        pin=draw(st.text("0123456789", max_size=6)),
        profiles=tuple(draw(st.lists(st.integers(0, 100), max_size=4, unique=True))),
        expiration_date=draw(_DATES),
        start_date=gated("start_date", _DATES),
        active=gated("active", st.booleans()),
        send_code_to_locks=gated("send_code_to_locks", st.booleans()),
        temporary=gated("temporary", st.booleans()),
        name=draw(_NAMES),
    )
    return FirmwareLevel(draw(st.sampled_from(levels))), draw(st.integers(0, 99999)), draw(st.integers(0, 255)), user


def _user_round_trip(data: st.DataObject) -> None:
    level, account, term, user = data.draw(_user_case())
    encoded = encode_user_row(user, level=level, account=account, key_term=term)
    row, end = encoded.text[:-1], encoded.text[-1]
    assert end == "\x1e"
    assert len(row) == USER_ROWS.select(level).length + len(user.name)
    assert decode_user_row(row, level=level, account=account, key_term=term) == user


@st.composite
def _profile_case(draw: st.DrawFn) -> tuple[FirmwareLevel, UserProfile]:
    levels, layout = draw(st.sampled_from(PROFILE_ROWS.entries))
    names = {spec.name for spec in layout.fields}
    areas = st.lists(st.integers(1, 32), unique=True).map(lambda areas: tuple(sorted(areas)))
    doors = st.lists(st.integers(1, 16), max_size=4).map(tuple)
    profile = UserProfile(
        number=draw(st.integers(1, 100)),
        arm_disarm_areas=draw(areas),
        access_areas=draw(areas),
        output_group=draw(st.integers(0, 20)),
        menu_options=draw(st.tuples(*(st.integers(0, 255) for _ in range(4)))),
        schedules=tuple(draw(st.lists(st.integers(1, 99), max_size=8))),
        rearm_delay=draw(st.integers(0, 999)),
        inactive_audit_days=draw(st.integers(0, 999)) if "inactive_audit_days" in names else None,
        private_doors=draw(doors) if "private_doors" in names else None,
        name=draw(_NAMES),
    )
    return FirmwareLevel(draw(st.sampled_from(levels))), profile


def _profile_round_trip(data: st.DataObject) -> None:
    level, profile = data.draw(_profile_case())
    encoded = encode_profile_row(profile, level=level)
    assert encoded.text.endswith("\x1e")
    assert len(encoded.text) == PROFILE_ROWS.select(level).length + len(profile.name) + 1
    assert decode_profile_row(encoded.text[:-1], level=level) == profile


_ROUND_TRIPS: dict[str, Callable[[st.DataObject], None]] = {"user": _user_round_trip, "profile": _profile_round_trip}


@pytest.mark.parametrize("kind", list(_ROUND_TRIPS))
@given(data=st.data())
def test_row_encoding_round_trips(kind: str, data: st.DataObject) -> None:
    # Every layout of both tables: any model the layout can carry encodes to a row of the layout's length that the
    # library decoder reads back unchanged (the fake's independent oracle checks the bytes in the round-trip tests).
    _ROUND_TRIPS[kind](data)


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


# B3 (bench): an unused user and profile, zero rights; overridable for the bench panel.
_TEST_USER_NUMBER = int(os.environ.get("PYDMP_BENCH_TEST_USER", "9990"))
_TEST_PROFILE_NUMBER = int(os.environ.get("PYDMP_BENCH_TEST_PROFILE", "99"))


def _zero_rights_profile(level: FirmwareLevel) -> UserProfile:
    # "?U" [F]: a profile with no area, no menu bit and no audit days is unpopulated, cleared by !U and never listed,
    # so the audit days (999, no right) are its only nonzero field; levels <= 171 have none (not bench-covered).
    names = {spec.name for spec in PROFILE_ROWS.select(level).fields}
    return UserProfile(
        number=_TEST_PROFILE_NUMBER,
        arm_disarm_areas=(),
        access_areas=(),
        output_group=0,
        menu_options=(0, 0, 0, 0),
        schedules=(),
        rearm_delay=0,
        inactive_audit_days=999 if "inactive_audit_days" in names else None,
        private_doors=() if "private_doors" in names else None,
        name="PYDMP TEST",
    )


def _test_user(level: FirmwareLevel, dates: UserCode) -> UserCode:
    # The blank date encoding is not established (open item 9 [bench]): the dates are copied from a user the panel
    # itself wrote, never invented.
    names = {spec.name for spec in USER_ROWS.select(level).fields}
    flags = {
        flag: (flag == "active") if flag in names else None for flag in ("active", "send_code_to_locks", "temporary")
    }
    return UserCode(
        number=_TEST_USER_NUMBER,
        code=f"{secrets.randbelow(900000) + 100000}",  # never printed: UserCode hides it from repr
        pin="",
        profiles=(_TEST_PROFILE_NUMBER,),
        expiration_date=dates.expiration_date,
        start_date=dates.start_date,
        name="PYDMP TEST",
        **flags,
    )


async def _free_test_profile(panel: DMPPanel) -> tuple[UserProfile, bool]:
    """The zero-rights test profile and whether the panel holds it; skip if the number holds another profile."""
    profile = _zero_rights_profile(panel.identity.firmware_level)
    current = [p for p in await panel.get_user_profiles() if p.number == profile.number]
    if current and current != [profile]:
        pytest.skip(f"profile {profile.number} is in use")
    return profile, bool(current)


async def _ensure_test_profile(panel: DMPPanel) -> UserProfile:
    """The zero-rights test profile, written when absent; skip if the number holds another profile."""
    profile, present = await _free_test_profile(panel)
    if not present:
        await panel.write_profile(profile)
    return profile


type _Record = Callable[[str, object], None]


async def _profile_written_and_read(panel: DMPPanel, record: _Record) -> None:
    del record
    profile, _ = await _free_test_profile(panel)  # a zero-rights row left by an earlier run is not in use
    try:
        await panel.write_profile(profile)
        assert [p for p in await panel.get_user_profiles() if p.number == profile.number] == [profile]
    finally:
        await panel.write_profile(profile)  # no profile delete on the wire: leave the zero-rights row


def _deleted(user: UserCode) -> bool:
    return (user.code, user.pin, user.profiles) == ("", "", ())


async def _user_written_read_and_deleted(panel: DMPPanel, record: _Record) -> None:
    await _ensure_test_profile(panel)
    users = await panel.get_user_codes()
    if not all(_deleted(u) for u in users if u.number == _TEST_USER_NUMBER):
        pytest.skip(f"user {_TEST_USER_NUMBER} is in use")
    dates = next((u for u in users if u.number != _TEST_USER_NUMBER and not _deleted(u)), None)
    if dates is None:
        pytest.skip("no user to copy the dates from")
    user = _test_user(panel.identity.firmware_level, dates)
    try:
        await panel.write_user(user)
        (read,) = [u for u in await panel.get_user_codes() if u.number == user.number]
        # Open item 9 [bench]: the panel may derive the PIN from the code (feature 6) or clear it ("Writes" [F]), so
        # the PIN is not compared; its length (never its value) is recorded as the B3 evidence. The code is compared
        # outside any rewritten assert, whose failure report would print both values.
        assert replace(read, code="", pin="") == replace(user, code="", pin="")
        code_matches = hmac.compare_digest(read.code, user.code)
        assert code_matches, "the written code did not read back (value withheld)"
        record("pin_digits_read_back", len(read.pin))
    finally:
        with contextlib.suppress(DMPInvalidParameterError):  # the write never landed: no such user
            await panel.delete_user(user.number)
    # Open item 9 [bench]: a deleted user is either gone or still listed with the delete fill.
    assert all(_deleted(u) for u in await panel.get_user_codes() if u.number == user.number)


_HAZARDOUS_ROUND_TRIPS: dict[str, Callable[[DMPPanel, _Record], Awaitable[None]]] = {
    "user": _user_written_read_and_deleted,
    "profile": _profile_written_and_read,
}
_LEFT_OVER_PROFILE = Scenario(profiles=(*DEFAULT_PROFILES, _zero_rights_profile(FirmwareLevel(213))))


# Writes (hazardous), B3: the fake reads every row with its own oracle; the bench panel needs
# PYDMP_BENCH_ALLOW_HAZARDOUS=1 on top of --bench (guard-unset proves the guard select_bench_target installs whenever
# it picks the bench panel for panel_target: it keys on the panel a test builds, so a test that forgets
# bench(hazardous=True) still cannot write to the bench panel).
@pytest.mark.bench(hazardous=True)
@pytest.mark.parametrize(
    ("row", "panel_target"),
    [
        *(pytest.param(row, None, id=row) for row in _HAZARDOUS_ROUND_TRIPS),
        # A second B3 run, or one after the user row: the zero-rights test profile left on the panel is not in use.
        pytest.param("profile", _LEFT_OVER_PROFILE, id="profile-left-over"),
        pytest.param("guard-unset", None, id="guard-unset"),
    ],
    indirect=["panel_target"],
)
async def test_hazardous_write_round_trip(
    panel_target: PanelTarget, row: str, record_property: Callable[[str, object], None]
) -> None:
    if row == "guard-unset":
        environ = dict.fromkeys(BENCH_ENV, "set")
        with pytest.MonkeyPatch.context() as patch, pytest.raises(pytest.skip.Exception, match="ALLOW_HAZARDOUS"):
            select_bench_target(bench=True, marked=True, hazardous=True, environ=environ, monkeypatch=patch)
        with pytest.MonkeyPatch.context() as patch:
            # A bench test not marked hazardous: picking the bench panel installs the guard.
            assert select_bench_target(bench=True, marked=True, environ=environ, monkeypatch=patch) is not None
            DMPPanel(port=panel_target.port)  # a read-only panel is still built
            for build in (
                lambda: DMPPanel(port=panel_target.port, allow_hazardous=True),
                lambda: Session(account="1", allow_hazardous=True),
            ):
                with pytest.raises(pytest.skip.Exception, match="PYDMP_BENCH_ALLOW_HAZARDOUS"):
                    build()
        with pytest.MonkeyPatch.context() as patch:
            consented = {**environ, "PYDMP_BENCH_ALLOW_HAZARDOUS": "1"}
            select_bench_target(bench=True, marked=True, environ=consented, monkeypatch=patch)
            DMPPanel(port=panel_target.port, allow_hazardous=True)  # consented: built
        assert panel_target.fake is None or panel_target.fake.requests == ()
        return
    panel = DMPPanel(port=panel_target.port, timeout=5.0, allow_hazardous=True)
    await panel.connect(panel_target.host, panel_target.account, panel_target.key)
    try:
        await _HAZARDOUS_ROUND_TRIPS[row](panel, record_property)
    except pytest.skip.Exception as skipped:
        if panel_target.fake is not None:  # the fake holds exactly the scenario: a skip there hides a broken row
            pytest.fail(f"{row} skipped against the fake panel: {skipped.msg}")
        raise
    finally:
        await panel.disconnect()


# Writes: the panel skips its duplicate-code check on a !V2 session, so write_user reads every user first, never
# from the cache, and refuses to write when a user row cannot be read (its code could be the duplicate).
_TEST_USER_ROW = render_user_row(TEST_USER, level=213, account=1, key="ABCD1234")
_UNREADABLE_PAGE = "*P=" + _TEST_USER_ROW[:4] + "G" + _TEST_USER_ROW[5:] + "\x1e----"  # a non-hex code digit
# "Writes": the panel compares codes as BCD with F digits skipped, so a stored 12F34 is 1234.
_INTERIOR_F_PAGE = "*P=" + render_user_row(replace(TEST_USER, code="12F34"), level=213, account=1, key="ABCD1234")
# A row seed mismatch (a row coded with another key term) never makes a row unreadable: XOR output is always hex. It
# decodes to a code with A-E digits, which the panel never stores, so the row's true code is unknown.
_OTHER_KEY = "WXYZ9876"
_MISDECODED_PAGE = "*P=" + render_user_row(TEST_USER, level=213, account=1, key=_OTHER_KEY) + "\x1e----"
# An empty scan leaves no row to check the row seed against; with a key outside the proven uppercase-hex form
# (open item 5 **[bench]**) the user's own code would be stored XOR a wrong keystream, so nothing is written.
_EMPTY_PAGE = "*P=----"


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("fake_panel", "user", "page", "error"),
    [
        pytest.param(
            None,
            replace(TEST_USER, number=_TEST_USER_NUMBER, pin="", name="PYDMP TEST"),
            None,
            (DMPInvalidParameterError, r"^write_user\.code: already assigned"),
            id="other-users-code",
        ),
        pytest.param(
            None,
            replace(TEST_USER, number=_TEST_USER_NUMBER, pin="", name="PYDMP TEST"),
            _INTERIOR_F_PAGE + "\x1e----",
            (DMPInvalidParameterError, r"^write_user\.code: already assigned"),
            id="other-users-code-with-interior-F",
        ),
        pytest.param(None, replace(TEST_USER, pin="", name="RENAMED"), None, None, id="same-user-own-code"),
        pytest.param(
            None,
            replace(TEST_USER, number=_TEST_USER_NUMBER, code="482913", pin="", name="PYDMP TEST"),
            _UNREADABLE_PAGE,
            (DMPInvalidResponseError, r"^write_user: 1 row\(s\) could not be read"),
            id="unreadable-user-row",
        ),
        pytest.param(
            None,
            replace(TEST_USER, number=_TEST_USER_NUMBER, pin="", name="PYDMP TEST"),
            _MISDECODED_PAGE,
            (DMPInvalidResponseError, r"^write_user: a user row did not decode"),
            id="misdecoded-user-row",
        ),
        *(
            pytest.param(
                Scenario(key=key),
                replace(TEST_USER, number=_TEST_USER_NUMBER, pin="", name="PYDMP TEST"),
                _EMPTY_PAGE,
                (DMPInvalidResponseError, r"^write_user: no user row to check the row seed against"),
                id=f"empty-scan-{name}-key",
            )
            for name, key in (("lowercase", "abcd1234"), ("short", "ABCD    "))
        ),
        # The default key ABCD1234 is the proven uppercase-hex form: an empty scan still writes.
        pytest.param(None, replace(TEST_USER, pin="", name="RENAMED"), _EMPTY_PAGE, None, id="empty-scan-proven-key"),
    ],
    indirect=["fake_panel"],
)
async def test_write_user_rejects_conflicting_codes(
    fake_panel: FakePanel, user: UserCode, page: str | None, error: tuple[type[Exception], str] | None
) -> None:
    panel = DMPPanel(port=fake_panel.port, timeout=2.0, allow_hazardous=True)
    await panel.connect(fake_panel.host, fake_panel.scenario.account, fake_panel.scenario.key)
    try:
        assert await panel.check_code(TEST_USER.code) == TEST_USER  # loads the user cache
        mark = len(fake_panel.requests)
        if page is not None:
            fake_panel.script("?P=0000", page)
        if error is None:
            await panel.write_user(user)
            # The write invalidated the cache: the next lookup reads the renamed user, not the cached one.
            assert await panel.check_code(TEST_USER.code, refresh_if_missing=False) == user
        else:
            with pytest.raises(error[0], match=error[1]):
                await panel.write_user(user)
    finally:
        await panel.disconnect()
    roots = [frame[6:9] for frame in fake_panel.requests[mark:]]
    assert roots.count(b"!P=") == (error is None)
    assert roots[0] == b"?P="  # a fresh scan after the cache was loaded


async def _write_queued_across_a_reconnect(panel: DMPPanel, other: FakePanel, queued_call: str) -> None:
    written = replace(TEST_USER, number=3, code="246810", pin="", name="QUEUED")
    calls = {"write": lambda: panel.write_user(written), "delete": lambda: panel.delete_user(TEST_USER.number)}
    async with panel._write_lock:  # stands in for another write still running
        queued = asyncio.create_task(calls[queued_call]())
        await asyncio.sleep(0)  # the write now waits on the lock
        await panel.disconnect()
        panel.port = other.port
        await panel.connect(other.host, other.scenario.account, other.scenario.key)
    await queued
    users = {user.number: user for user in await panel.get_user_codes()}
    if queued_call == "delete":
        assert TEST_USER.number not in users or _deleted(users[TEST_USER.number])
        return
    read = users[written.number]
    assert hmac.compare_digest(read.code, written.code), "the queued write stored another code (value withheld)"


# The scan, the duplicate check and the write run under one lock: two writes of one code from one panel never both
# pass the check, whatever order the session interleaves them in. A write queued on the lock while the panel
# reconnects (another remote key, so another row seed) encodes its row on the connection it scanned.
@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    "queued_call",
    [
        pytest.param(None, id="same-session"),
        pytest.param("write", id="reconnect-while-queued"),
        pytest.param("delete", id="delete-reconnect-while-queued"),
    ],
)
async def test_concurrent_writes_never_both_pass_the_duplicate_check(
    fake_panel: FakePanel, make_fake_panel: Callable[..., FakePanel], queued_call: str | None
) -> None:
    panel = DMPPanel(port=fake_panel.port, timeout=2.0, allow_hazardous=True)
    await panel.connect(fake_panel.host, fake_panel.scenario.account, fake_panel.scenario.key)
    try:
        if queued_call is not None:
            other = make_fake_panel(Scenario(key=_OTHER_KEY))
            await _write_queued_across_a_reconnect(panel, other, queued_call)
            return
        results = await asyncio.gather(
            *(panel.write_user(replace(TEST_USER, number=n, code="777123", pin="")) for n in (2, 3)),
            return_exceptions=True,
        )
    finally:
        await panel.disconnect()
    refused = [result for result in results if isinstance(result, DMPInvalidParameterError)]
    assert len(refused) == 1
    assert str(refused[0]).startswith("write_user.code: already assigned")
    assert results.count(None) == 1
    assert [frame[6:9] for frame in fake_panel.requests].count(b"!P=") == 1


# delete_user reads ?P=<n>, which answers with the first users at or after n: only user n's own row is deleted. A
# page led by another user means no such user; a row it cannot read may be user n's, so it writes nothing.
_SEVEN = replace(TEST_USER, number=7, code="7777", name="SEVEN")
_TWO_USERS = Scenario(users=(TEST_USER, _SEVEN))
_FIVE_ROW = render_user_row(replace(TEST_USER, number=5), level=213, account=1, key="ABCD1234")
_SEVEN_ROW = render_user_row(_SEVEN, level=213, account=1, key="ABCD1234")


def _five_page(key: str = "ABCD1234", **changes: Any) -> str:
    return "*P=" + render_user_row(replace(TEST_USER, number=5, **changes), level=213, account=1, key=key) + "\x1e----"


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("fake_panel", "page", "error"),
    [
        pytest.param(
            _TWO_USERS, None, (DMPInvalidParameterError, r"^delete_user\.number: no such user"), id="next-user-kept"
        ),
        pytest.param(
            _TWO_USERS,
            "*P=" + _FIVE_ROW[:4] + "G" + _FIVE_ROW[5:] + "\x1e" + _SEVEN_ROW + "\x1e----",
            (DMPInvalidResponseError, r"^delete_user: the user's row could not be read"),
            id="unreadable-row",
        ),
        # A row that cannot be a stored record (A-E code or PIN digit, profile 101-254) did not decode.
        *(
            pytest.param(
                _TWO_USERS,
                page,
                (DMPInvalidResponseError, r"^delete_user: a user row did not decode"),
                id=f"misdecoded-row-{name}",
            )
            for name, page in (
                ("other-key", _five_page(_OTHER_KEY)),
                ("code-not-bcd", _five_page(code="12A4")),
                ("pin-not-bcd", _five_page(pin="5B")),
                ("profile-150", _five_page(profiles=(150,))),
            )
        ),
    ],
    indirect=["fake_panel"],
)
async def test_delete_user_writes_only_the_users_own_row(
    fake_panel: FakePanel, page: str | None, error: tuple[type[Exception], str]
) -> None:
    panel = DMPPanel(port=fake_panel.port, timeout=2.0, allow_hazardous=True)
    await panel.connect(fake_panel.host, fake_panel.scenario.account, fake_panel.scenario.key)
    mark = len(fake_panel.requests)
    try:
        if page is not None:
            fake_panel.script("?P=0005", page)
        with pytest.raises(error[0], match=error[1]):
            await panel.delete_user(5)
    finally:
        await panel.disconnect()
    assert [frame[6:] for frame in fake_panel.requests[mark:-1]] == [b"?P=0005\r"]  # then only the !V0 logout
    assert fake_panel.scenario.users == (TEST_USER, _SEVEN)


# "Writes" [F], panel feature 6 off (the fake's model): the sent PIN is kept only if one of the user's profiles has
# menu byte 4 bit 2 set, otherwise it is cleared; the temporary flag is cleared when the name is empty or the
# expiration date's middle cell is 00. The read-back on a real panel is open item 9 [bench].
_PIN_PROFILE = replace(DEFAULT_PROFILES[0], number=2, menu_options=(0, 0, 0, 0x04), name="PIN")
_TEMPORARY = {"temporary": True, "expiration_date": "150627"}


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("changes", "stored"),
    [
        pytest.param({"profiles": (2,)}, {}, id="profile-allows-pin"),
        pytest.param({"profiles": (1,)}, {"pin": ""}, id="pin-cleared"),
        pytest.param(_TEMPORARY, {}, id="temporary-kept"),
        pytest.param({**_TEMPORARY, "name": ""}, {"temporary": False}, id="temporary-cleared-by-empty-name"),
        pytest.param(
            {**_TEMPORARY, "expiration_date": "150027"}, {"temporary": False}, id="temporary-cleared-by-00-cell"
        ),
    ],
)
@pytest.mark.parametrize("fake_panel", [Scenario(profiles=(*DEFAULT_PROFILES, _PIN_PROFILE))], indirect=True)
async def test_fake_stores_a_written_user_by_the_firmware_rules(
    fake_panel: FakePanel, changes: dict[str, Any], stored: dict[str, Any]
) -> None:
    base = replace(TEST_USER, number=6, code="482913", pin="7531", profiles=(2,), name="PIN TEST")
    user = replace(base, **changes)
    panel = DMPPanel(port=fake_panel.port, timeout=2.0, allow_hazardous=True)
    await panel.connect(fake_panel.host, fake_panel.scenario.account, fake_panel.scenario.key)
    try:
        await panel.write_user(user)
        assert [u for u in await panel.get_user_codes() if u.number == 6] == [replace(user, **stored)]
    finally:
        await panel.disconnect()


# A write whose ack never arrives may still have landed: the user cache behind check_code() is dropped anyway, so
# a replaced or deleted code is never answered from it (the closed session makes the lookup fail instead).
@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda panel: panel.write_user(replace(TEST_USER, code="482913", pin="")), id="write-user"),
        pytest.param(lambda panel: panel.delete_user(TEST_USER.number), id="delete-user"),
    ],
)
async def test_lost_write_ack_drops_the_user_cache(
    fake_panel: FakePanel, write: Callable[[DMPPanel], Awaitable[None]]
) -> None:
    panel = DMPPanel(port=fake_panel.port, timeout=0.5, allow_hazardous=True)
    await panel.connect(fake_panel.host, fake_panel.scenario.account, fake_panel.scenario.key)
    try:
        assert await panel.check_code(TEST_USER.code) == TEST_USER  # loads the user cache
        fake_panel.script("!P=")  # the write is read but never answered
        with pytest.raises(DMPTimeoutError):
            await write(panel)
        with pytest.raises(DMPConnectionError):
            await panel.check_code(TEST_USER.code, refresh_if_missing=False)
    finally:
        await panel.disconnect()


# A check_code() refresh that read the users before a write must not install them after it, even when the writing
# task is cancelled right after its ack (an asyncio.timeout() around delete_user expiring during a long ?P= scan).
# Nor may the discarded read answer the lookup: it reads the users again, so a code the write never touched is
# still found.
_MANY_USERS = Scenario(
    users=(TEST_USER, *(replace(TEST_USER, number=n, code=f"{5000 + n}", pin="", name=f"U{n}") for n in range(2, 41)))
)
_USER_2, _USER_40 = _MANY_USERS.users[1], _MANY_USERS.users[-1]


@pytest.mark.usefixtures("rate_limit_off")
@pytest.mark.parametrize(
    ("code", "deleted", "found"),
    [
        pytest.param(TEST_USER.code, TEST_USER, None, id="deleted-code"),
        pytest.param(_USER_2.code, _USER_40, _USER_2, id="untouched-code"),
    ],
)
@pytest.mark.parametrize("fake_panel", [_MANY_USERS], indirect=True)
async def test_write_cancelled_after_its_ack_still_drops_an_in_flight_refresh(
    fake_panel: FakePanel, code: str, deleted: UserCode, found: UserCode | None
) -> None:
    panel = DMPPanel(port=fake_panel.port, timeout=2.0, allow_hazardous=True)
    await panel.connect(fake_panel.host, fake_panel.scenario.account, fake_panel.scenario.key)
    try:
        lookup = asyncio.create_task(panel.check_code(code))  # the cache is empty: a ?P= scan starts
        await asyncio.sleep(0)
        delete = asyncio.create_task(panel.delete_user(deleted.number))
        bodies: list[bytes] = []
        while not any(b.startswith(b"!P=") for b in bodies[:-1]):  # a request after the !P=: its ack was read
            await asyncio.sleep(0.001)
            bodies = [frame[6:] for frame in fake_panel.requests]
        for _ in range(20):  # let the delete reach its cache invalidation
            await asyncio.sleep(0)
        assert not lookup.done()  # the scan that read the users before the write is still running
        delete.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await delete
        assert await lookup == found
        assert all(u.code != deleted.code for u in fake_panel.scenario.users)  # the delete landed
        assert await panel.check_code(deleted.code, refresh_if_missing=False) is None
    finally:
        await panel.disconnect()
