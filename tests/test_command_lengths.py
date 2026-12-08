"""Golden request frames: every registry spec renders the reference bytes (docs/protocol.md).

A request is ``@`` + the account right-justified to 5 characters + the body + CR ("Framing"). The
expected frames are written from the reference, never derived from the code under test. Rows name the
registry constant as a string and resolve it in the test body, so a row for a spec a later PR adds is
one failed row, not a collection error.
"""

from enum import Enum

import pytest

from pydmp.crypto import key_term
from pydmp.model.snapshot import FirmwareLevel
from pydmp.model.state import OutputState
from pydmp.testing.obfuscation import KAT_ROWS
from pydmp.wire import registry
from pydmp.wire.encoders.profiles import encode_profile_row
from pydmp.wire.encoders.users import encode_user_row
from pydmp.wire.framing import encode_request
from pydmp.wire.pages.profiles import decode_profile_row

_CLOCK: dict[str, object] = {"mm": 5, "ss": 9, "month": 12, "day": 6, "yy": 26, "w": 1, "zz": 5}
"""Set time ``!D`` fields besides ``hh`` (``w`` is an input here: no weekday claim)."""
_KAT = KAT_ROWS[1]
_USER_ROW = encode_user_row(
    _KAT.user, level=FirmwareLevel(_KAT.level), account=_KAT.account, key_term=key_term(_KAT.key)
)
"""The hand-derived ``ABCD1234`` known-answer row (pydmp.testing.obfuscation), as an ``!P=`` row."""
_PROFILE_TEXT = (
    "004" + "C8000001" + "0F000000" + "000" + "00000000" + "-" * 16 + "000" + "000" + "000000000000" + "MASKS"
)
_PROFILE_ROW = encode_profile_row(decode_profile_row(_PROFILE_TEXT, level=FirmwareLevel(213)), level=FirmwareLevel(213))


# (str, Enum), not StrEnum: its members format as 'Mode.STEADY', the case the fields must normalise.
class _Mode(str, Enum):  # noqa: UP042
    STEADY = "S"


class _Door(str, Enum):  # noqa: UP042
    D01 = "D01"


class _ForgedInt(int):
    """An int whose own formatting and arithmetic would render a value the field never checked."""

    def __format__(self, spec: str) -> str:
        return "999"

    def __mod__(self, other: int) -> "_ForgedInt":
        del other
        return self

    def __add__(self, other: int) -> "_ForgedInt":
        del other
        return self


class _ForgedKey(str):
    """A str whose own methods would render bytes the field never checked."""

    def __format__(self, spec: str) -> str:
        return "!E004"

    def rstrip(self, chars: str | None = None) -> "_ForgedKey":
        del chars
        return self

    def ljust(self, width: object, fillchar: object = " ") -> "_ForgedKey":
        del width, fillchar
        return self

    def upper(self) -> str:
        return "\r@    1!E004"


@pytest.mark.parametrize(
    ("spec_name", "values", "expected"),
    [
        # Session commands
        pytest.param("LOGIN", {"key": "TESTKEY"}, b"@    1!V2TESTKEY \r", id="login-pads-to-8 (Login !V2)"),
        pytest.param("LOGIN", {"key": "ABCD1234"}, b"@    1!V2ABCD1234\r", id="login-exact-8 (Login !V2)"),
        pytest.param("LOGIN", {"key": " " * 16}, b"@    1!V2        \r", id="login-blank-16-spaces (Login !V2)"),
        pytest.param("LOGOUT", {}, b"@    1!V0\r", id="logout (Logout !V0)"),
        pytest.param("KEEP_ALIVE", {}, b"@    1!H\r", id="keep-alive (Keep-alive !H)"),
        # Status queries
        pytest.param("VERSION", {}, b"@    1? \r", id="version (Version ? )"),
        pytest.param("IDENTITY", {}, b"@    1?ZX1\r", id="identity (Identity ?ZX1)"),
        pytest.param("SYSTEM_STATUS", {}, b"@    1?WS\r", id="system-status (System status ?WS)"),
        pytest.param("INVENTORY", {}, b"@    1?WX\r", id="inventory (Inventory ?WX)"),
        pytest.param("AREA_STATUS", {"area": 1}, b"@    1?WA01\r", id="areas-01 (Areas ?WA<aa>)"),
        pytest.param("AREA_STATUS", {"area": 32}, b"@    1?WA32\r", id="areas-32 (Areas ?WA<aa>)"),
        # "Loop ?WA<last+1> until *WA--": after area 32 the terminating request is ?WA33.
        pytest.param("AREA_STATUS", {"area": 33}, b"@    1?WA33\r", id="areas-33-terminator (Areas ?WA<aa>)"),
        pytest.param("ZONE_SCAN_START", {"start": 1}, b"@    1?WB**Y001\r", id="zones-seed (Zones ?WB)"),
        pytest.param("ZONE_SCAN_NEXT", {}, b"@    1?WB\r", id="zones-next (Zones ?WB)"),
        pytest.param("OUTPUT_STATUS", {"output": 1}, b"@    1?WQ001\r", id="outputs-001 (Outputs ?WQ<sss>)"),
        pytest.param("OUTPUT_STATUS", {"output": "D01"}, b"@    1?WQD01\r", id="outputs-door (Outputs ?WQ<sss>)"),
        pytest.param("OUTPUT_STATUS", {"output": "D05"}, b"@    1?WQD05\r", id="outputs-door-05 (Outputs ?WQ<sss>)"),
        pytest.param(
            "OUTPUT_STATUS",
            {"output": "005"},
            b"@    1?WQ005\r",
            id="outputs-resend-last (Outputs ?WQ<sss>; open item 4 [bench])",
        ),
        # Control commands
        pytest.param(
            "ARM",
            {"areas": [1], "bypass": False, "force": False, "instant": False},
            b"@    1!C01,NNN\r",
            id="arm-refuse (Arm !C)",
        ),
        pytest.param(
            "ARM",
            {"areas": [1], "bypass": True, "force": False, "instant": True},
            b"@    1!C01,YNY\r",
            id="arm-bypass-instant (Arm !C)",
        ),
        pytest.param(
            "ARM",
            {"areas": [1, 2], "bypass": False, "force": False, "instant": False},
            b"@    1!C0102,NNN\r",
            id="arm-two-areas (Arm !C)",
        ),
        pytest.param(
            "ARM",
            {"areas": [32], "bypass": False, "force": True, "instant": False},
            b"@    1!C32,NYN\r",
            id="arm-area-32-force (Arm !C)",
        ),
        pytest.param("DISARM", {"areas": [1]}, b"@    1!O01\r", id="disarm (Disarm !O)"),
        pytest.param("DISARM", {"areas": [1, 2]}, b"@    1!O0102\r", id="disarm-two-areas (Disarm !O)"),
        pytest.param("BYPASS_ZONE", {"zone": 1}, b"@    1!X001\r", id="bypass (Zone bypass !X)"),
        pytest.param("RESTORE_ZONE", {"zone": 1}, b"@    1!Y001\r", id="restore (Zone reset !Y)"),
        pytest.param("SET_OUTPUT", {"output": 1, "mode": "S"}, b"@    1!Q001S\r", id="output-steady (Outputs !Q)"),
        # !QD01S is unconfirmed: docs/protocol.md open item 6 [bench].
        pytest.param(
            "SET_OUTPUT",
            {"output": "D01", "mode": "S"},
            b"@    1!QD01S\r",
            id="output-door [bench] open item 6 (Outputs !Q)",
        ),
        pytest.param(
            "SET_OUTPUT", {"output": "F20", "mode": "P"}, b"@    1!QF20P\r", id="output-favorite-20 (Outputs !Q)"
        ),
        pytest.param("SET_OUTPUT", {"output": 450, "mode": "T"}, b"@    1!Q450T\r", id="output-wireless (Outputs !Q)"),
        pytest.param(
            "SET_OUTPUT",
            {"output": 1, "mode": OutputState.TEMPORAL},
            b"@    1!Q001T\r",
            id="output-temporal (Outputs !Q)",
        ),
        pytest.param(
            "SET_OUTPUT",
            {"output": "001", "mode": OutputState.MOMENTARY},
            b"@    1!Q001M\r",
            id="output-momentary (Outputs !Q)",
        ),
        pytest.param(
            "SET_OUTPUT", {"output": "F05", "mode": "P"}, b"@    1!QF05P\r", id="output-favorite-05 (Outputs !Q)"
        ),
        pytest.param("SILENCE_ALARM", {}, b"@    1!Q000O\r", id="alarm-silence (Outputs !Q: !Q000O)"),
        pytest.param("SENSOR_RESET", {"selector": "001"}, b"@    1!E001\r", id="sensor-reset (Sensor reset !E001)"),
        pytest.param("DOOR_ACCESS", {"door": 96}, b"@    1!J96\r", id="door-access-96 (Door access !J<NN>)"),
        pytest.param(
            "KEYPAD_MESSAGE",
            {"keypad": 1, "length": 5, "text": "Hello"},
            b"@    1!M0105HELLO" + b" " * 11 + b"\r",
            id="keypad-message (Keypad message !M<NN><LL><text>: upper-case, LL, padded to 16)",
        ),
        pytest.param(
            "KEYPAD_CLEAR",
            {"keypad": 2},
            b"@    1!M0201^" + b" " * 15 + b"\r",
            id="keypad-clear (Keypad message: ^ + 15 spaces clears)",
        ),
        pytest.param("GET_CLOCK", {}, b"@    1?EMS0000000001\r", id="get-time (Get time ?EM: pure clock read)"),
        # Event history ?EM<m><UUUUU><LLLLL> (older, then newer bound, minutes ago) and ?EI<NNNNN> from 00000.
        pytest.param(
            "EVENT_WINDOW",
            {"buffer": "S", "older": 60, "newer": 0},
            b"@    1?EMS0006000000\r",
            id="event-window-standard-60 (Get time / event history ?EM)",
        ),
        pytest.param(
            "EVENT_WINDOW",
            {"buffer": "D", "older": 65535, "newer": 0},
            b"@    1?EMD6553500000\r",
            id="event-window-door-max (Get time / event history ?EM)",
        ),
        pytest.param("EVENT_ROWS", {"index": 0}, b"@    1?EI00000\r", id="event-rows-00000 (Event history ?EI)"),
        # Set time !D: hh is 12 at midnight, 01-11 AM, 92 at noon, 81-91 for 1-11 PM (field values in, bytes out).
        pytest.param(
            "SET_CLOCK", {**_CLOCK, "hh": 0}, b"@    1!D120509120626105\r", id="set-time-midnight-12 (Set time !D)"
        ),
        pytest.param("SET_CLOCK", {**_CLOCK, "hh": 7}, b"@    1!D070509120626105\r", id="set-time-am-07 (Set time !D)"),
        pytest.param(
            "SET_CLOCK", {**_CLOCK, "hh": 12}, b"@    1!D920509120626105\r", id="set-time-noon-92 (Set time !D)"
        ),
        pytest.param(
            "SET_CLOCK", {**_CLOCK, "hh": 23}, b"@    1!D910509120626105\r", id="set-time-pm-91 (Set time !D)"
        ),
        # User codes and profiles
        pytest.param("USER_CODES", {"user": 9999}, b"@    1?P=9999\r", id="user-codes-9999 (?P=<NNNN>)"),
        pytest.param("USER_PROFILES", {"profile": 100}, b"@    1?U100\r", id="profiles-100 (?U<NNN>)"),
        # Writes (hazardous): the read row, its name ending in 0x1E, then the 4-dash (!P=) or 3-dash (!U) tail.
        pytest.param(
            "WRITE_USER",
            {"row": _USER_ROW},
            b"@    1!P=" + _KAT.row.encode() + b"\x1e----\r",
            id="write-user-kat-row (Writes: !P=<rows>----)",
        ),
        pytest.param(
            "WRITE_PROFILE",
            {"row": _PROFILE_ROW},
            b"@    1!U" + _PROFILE_TEXT.encode() + b"\x1e---\r",
            id="write-profile-masks-row (Writes: !U<rows>---)",
        ),
        # Do not send > !E009<p><uuuu>: Remote Link's unpadded partition, a one-digit 1 (v213 ignores it), then
        # the user as 4 digits.
        pytest.param("FORGIVE_USER", {"user": 5}, b"@    1!E00910005\r", id="forgive-user-0005 (!E009<p><uuuu>)"),
        # Programming pages ?Z… (the page letter is case-sensitive)
        pytest.param("ZONE_PROGRAMMING", {"zone": 5}, b"@    1?ZL005\r", id="zone-programming-005 (?ZL<NNN>)"),
        pytest.param("ZONE_PROGRAMMING_LIST", {"start": 1}, b"@    1?Zl001\r", id="zone-list-001 (?Zl<NNN>)"),
        pytest.param("AREA_PROGRAMMING", {"start": 1}, b"@    1?Za01\r", id="area-programming-01 (?Za<NN>)"),
        pytest.param("OUTPUT_PROGRAMMING", {"start": 1}, b"@    1?Zi001\r", id="output-programming-001 (?Zi<NNN>)"),
        pytest.param("DEVICE_PROGRAMMING", {"start": 1}, b"@    1?ZF01\r", id="device-programming-01 (?ZF<NN>)"),
        pytest.param("OUTPUT_GROUP_PROGRAMMING", {"start": 1}, b"@    1?ZG001\r", id="output-groups-001 (?ZG<NNN>)"),
        pytest.param("KEY_FOB_PROGRAMMING", {"start": 1}, b"@    1?ZK001\r", id="key-fobs-001 (?ZK<NNN>)"),
        pytest.param("HOLIDAY_PROGRAMMING", {"half": "1"}, b"@    1?ZH1\r", id="holidays-1 (?ZH1)"),
        pytest.param("OUTPUT_OPTIONS_PROGRAMMING", {}, b"@    1?ZQ\r", id="output-options (?ZQ)"),
        # str/int subclasses (enums included) render as the plain value each field validated.
        pytest.param("LOGIN", {"key": _ForgedKey("TESTKEY")}, b"@    1!V2TESTKEY \r", id="key-str-subclass"),
        pytest.param(
            "KEYPAD_MESSAGE",
            {"keypad": 1, "length": 5, "text": _ForgedKey("Hello")},
            b"@    1!M0105HELLO" + b" " * 11 + b"\r",
            id="text-str-subclass",
        ),
        pytest.param("DISARM", {"areas": [_ForgedInt(1)]}, b"@    1!O01\r", id="digits-int-subclass"),
        pytest.param(
            "SET_CLOCK", {**_CLOCK, "hh": _ForgedInt(17)}, b"@    1!D850509120626105\r", id="hour12-int-subclass"
        ),
        pytest.param("SET_OUTPUT", {"output": 1, "mode": _Mode.STEADY}, b"@    1!Q001S\r", id="choice-str-enum"),
        pytest.param("OUTPUT_STATUS", {"output": _Door.D01}, b"@    1?WQD01\r", id="selector-str-enum"),
    ],
)
def test_command_payloads_and_lengths(spec_name: str, values: dict[str, object], expected: bytes) -> None:
    request = getattr(registry, spec_name).build(**values)
    assert encode_request("1", request.body) == expected
    assert "body=" not in repr(request)
