"""Every reply to a control command decides exactly one outcome (docs/protocol.md "Control commands").

Each row scripts the reply token the fake panel sends to one command and checks the return value or
the one typed exception, and that exactly that one request reached the panel. A row without a script is
answered by the fake itself (or, under ``--bench``, by the bench panel) and names every request it sends.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

import pytest

from pydmp import Area, DMPPanel, Zone
from pydmp.exceptions import (
    DMPAreaError,
    DMPArmRefusedError,
    DMPCommandNAKError,
    DMPCommandRejectedError,
    DMPConnectionError,
    DMPInvalidParameterError,
    DMPInvalidResponseError,
    DMPOutputError,
    DMPSessionExpiredError,
    DMPZoneError,
)
from pydmp.model.history import HistoryWindow
from pydmp.model.programming import ZoneType
from pydmp.model.results import ArmResult, FaultedZone
from pydmp.model.state import OutputState
from pydmp.model.users import UserCode, UserProfile
from pydmp.testing.obfuscation import KAT_ROWS, render_user_row
from pydmp.wire.codes import NakCode
from tests.fakes import CONNECT_FRAMES

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from tests.bench import PanelTarget

type Action = Callable[[DMPPanel], Awaitable[object]]


def _arm(panel: DMPPanel) -> Awaitable[object]:
    return panel.arm_areas([1])


def _disarm(panel: DMPPanel) -> Awaitable[object]:
    return panel.disarm_areas([1])


def _bypass(panel: DMPPanel) -> Awaitable[object]:
    return panel.bypass_zone(1)


def _restore(panel: DMPPanel) -> Awaitable[object]:
    return panel.restore_zone(1)


def _output(panel: DMPPanel) -> Awaitable[object]:
    return panel.set_output(1, OutputState.STEADY)


async def _door_temporal(panel: DMPPanel) -> object:
    door = panel.output("D01")
    await door.temporal()
    return door.state


async def _set_output_read_back(panel: DMPPanel) -> object:
    handle = panel.output(1)
    await panel.set_output("001", "M")  # type: ignore[arg-type]  # the 1.x letter shape still works at run time
    return handle.state


async def _set_output_refused_keeps_handle(panel: DMPPanel) -> object:
    handle = panel.output(1)
    handle.update_state(OutputState.OFF)
    with contextlib.suppress(DMPOutputError):
        await panel.set_output(1, OutputState.STEADY)
    return handle.state


def _silence(panel: DMPPanel) -> Awaitable[object]:
    return panel.silence_alarm()


async def _silence_and_door(panel: DMPPanel) -> object:
    """Bench item 6: alarm silence, then the bench strike on D01 on and always off again."""
    await panel.silence_alarm()
    try:
        await panel.set_output("D01", OutputState.STEADY)
    finally:
        await panel.set_output("D01", OutputState.OFF)
    return None


def _sensor_reset(panel: DMPPanel) -> Awaitable[object]:
    return panel.sensor_reset()


def _zone_handle_bypass(panel: DMPPanel) -> Awaitable[object]:
    return Zone(panel, 1).bypass()


def _zone_5_bypass(panel: DMPPanel) -> Awaitable[object]:
    return Zone(panel, 5, name="Front").bypass()


def _zone_5_restore(panel: DMPPanel) -> Awaitable[object]:
    return Zone(panel, 5, name="Front").restore()


async def _area_arm_state(panel: DMPPanel) -> object:
    area = Area(panel, 1)
    await area.arm(bypass_faulted=True, force_arm=False, instant=True)
    return area.state


async def _area_disarm_state(panel: DMPPanel) -> object:
    area = Area(panel, 1)
    await area.disarm()
    return area.state


def _users(panel: DMPPanel) -> Awaitable[object]:
    return panel.get_user_codes()


def _profiles(panel: DMPPanel) -> Awaitable[object]:
    return panel.get_user_profiles()


# ?ZL<NNN> v213: number(3) type(2) area(2), then the rest of the 98-character fixed part, the name and 0x1E.
_ZL_005 = "*ZL005NT01" + "-" * 91 + "FRONT\x1e"


async def _zone_programming(panel: DMPPanel, zone: int) -> object:
    """The read zones, the skipped count and the zone handles the read left (none existed before it)."""
    scan = await panel.get_zone_programming(zone=zone)
    return [(row.number, row.zone_type, row.name) for row in scan.records], scan.skipped, sorted(panel.zones)


def _zone_programming_5(panel: DMPPanel) -> Awaitable[object]:
    return _zone_programming(panel, 5)


def _zone_programming_15(panel: DMPPanel) -> Awaitable[object]:
    return _zone_programming(panel, 15)


def _devices(panel: DMPPanel) -> Awaitable[object]:
    return panel.get_device_programming()


def _door_1(panel: DMPPanel) -> Awaitable[object]:
    return panel.door_access(1)


def _door_9(panel: DMPPanel) -> Awaitable[object]:
    return panel.door_access(9)


def _keypad_hello(panel: DMPPanel) -> Awaitable[object]:
    return panel.keypad_message(1, "Hello")


def _keypad_clear(panel: DMPPanel) -> Awaitable[object]:
    return panel.keypad_message(2, "")


_SUNDAY = datetime.fromisoformat("2026-12-06T00:05:09")  # Sunday: w = 1; midnight hour: hh = 12


def _set_clock_echo(panel: DMPPanel) -> Awaitable[object]:
    return panel.set_clock(_SUNDAY)


def _set_clock_offset_3(panel: DMPPanel) -> Awaitable[object]:
    return panel.set_clock(_SUNDAY, offset_code=3)


def _set_clock_saturday(panel: DMPPanel) -> Awaitable[object]:
    return panel.set_clock(datetime.fromisoformat("2026-12-05T13:00:00"), offset_code=5)


def _get_clock(panel: DMPPanel) -> Awaitable[object]:
    return panel.get_clock()


def _event_history(panel: DMPPanel) -> Awaitable[object]:
    return panel.get_event_history(HistoryWindow(older_minutes=60))


# Writes (hazardous): a new user 9990 with profile 99, and profile 99 with no rights (the B3 bench values; the
# bench user copies its dates from an existing user, as "000000" for a blank date is not established: open item 9).
_NEW_USER = UserCode(
    number=9990,
    code="482913",
    pin="",
    profiles=(99,),
    expiration_date="000000",
    start_date="000000",
    active=True,
    send_code_to_locks=False,
    temporary=False,
    name="PYDMP TEST",
)
_NEW_PROFILE = UserProfile(
    number=99,
    arm_disarm_areas=(),
    access_areas=(),
    output_group=0,
    menu_options=(0, 0, 0, 0),
    schedules=(),
    rearm_delay=0,
    inactive_audit_days=999,
    private_doors=(),
    name="PYDMP TEST",
)
# The rows as the fake's own oracle renders them (default scenario: account 1, key ABCD1234, v213), never the
# encoder under test; "?U": number, two masks, group, menu, schedules, re-arm, audit days, doors, name.
_NEW_USER_ROW = render_user_row(_NEW_USER, level=213, account=1, key="ABCD1234") + "\x1e"
_NEW_PROFILE_ROW = "099" + "00000000" * 2 + "000" + "00000000" + "-" * 16 + "000" + "999" + "0" * 12 + "PYDMP TEST\x1e"


def _write_user(panel: DMPPanel) -> Awaitable[object]:
    return panel.write_user(_NEW_USER)


def _write_user_bad_pin(panel: DMPPanel) -> Awaitable[object]:
    return panel.write_user(replace(_NEW_USER, pin="12"))


def _write_profile(panel: DMPPanel) -> Awaitable[object]:
    return panel.write_profile(_NEW_PROFILE)


def _forgive_user(panel: DMPPanel) -> Awaitable[object]:
    return panel.forgive_user(1)


def _delete_user_5(panel: DMPPanel) -> Awaitable[object]:
    return panel.delete_user(5)


def _delete_user_0(panel: DMPPanel) -> Awaitable[object]:
    return panel.delete_user(0)


_FAULTED = "003" + "HALL MOTION".ljust(16) + "005" + "GARAGE".ljust(16)


@pytest.mark.parametrize(
    ("action", "script", "expected", "fields", "sent"),
    [
        pytest.param(
            _arm, ("!C01,NNN", "+C"), ArmResult(areas=(1,), bypassed=False, forced=False), {}, None, id="arm +C"
        ),
        pytest.param(
            _arm, ("!C01,NNN", "+CB"), ArmResult(areas=(1,), bypassed=True, forced=False), {}, None, id="arm +CB"
        ),
        pytest.param(
            _arm, ("!C01,NNN", "+CF"), ArmResult(areas=(1,), bypassed=False, forced=True), {}, None, id="arm +CF"
        ),
        pytest.param(
            _arm,
            ("!C01,NNN", "-CS" + _FAULTED),
            DMPArmRefusedError,
            {
                "faulted_zones": (FaultedZone(zone=3, name="HALL MOTION"), FaultedZone(zone=5, name="GARAGE")),
                "code": NakCode.CS,
            },
            None,
            id="arm -CS+rows",
        ),
        pytest.param(_arm, ("!C01,NNN", "-CA"), DMPAreaError, {"code": NakCode.CA}, None, id="arm -CA"),
        pytest.param(
            _disarm,
            ("!O01", "-OO"),
            DMPAreaError,
            {"text": "Command disabled in panel.", "command": "disarm"},
            None,
            id="-OO",
        ),
        pytest.param(_bypass, ("!X001", "-XP"), DMPZoneError, {"code": NakCode.XP}, None, id="bypass -XP"),
        pytest.param(_restore, ("!Y001", "-YU"), DMPZoneError, {"code": NakCode.YU}, None, id="restore -YU"),
        pytest.param(_output, ("!Q001S", "-Q"), DMPOutputError, {"code": NakCode.Q}, None, id="set_output -Q"),
        pytest.param(_sensor_reset, ("!E001", "+E"), None, {}, None, id="sensor_reset +E"),
        pytest.param(_bypass, ("!X001", "--"), DMPCommandRejectedError, {"command": "bypass_zone"}, None, id="--"),
        pytest.param(_sensor_reset, ("!E001", "+V"), DMPSessionExpiredError, {}, None, id="+V"),
        pytest.param(_arm, ("!C01,NNN", "+X"), DMPInvalidResponseError, {}, None, id="arm answered +X (desync)"),
        pytest.param(
            _bypass, ("!X001", "-CS" + _FAULTED), DMPInvalidResponseError, {}, None, id="bypass answered -CS (desync)"
        ),
        pytest.param(_zone_handle_bypass, ("!X001", None), DMPConnectionError, {}, None, id="Zone.bypass after drop"),
        pytest.param(_zone_5_bypass, ("!X005", "+X"), None, {}, None, id="zone-bypass-ack (Zone.bypass sends !X005)"),
        pytest.param(
            _zone_5_restore, ("!Y005", "+Y"), None, {}, None, id="zone-restore-ack (Zone.restore sends !Y005)"
        ),
        # An accepted arm or disarm invents no state: Area.state changes only on the next read (unread: None).
        pytest.param(_area_arm_state, ("!C01,YNY", "+C"), None, {}, None, id="Area.arm +C keeps state"),
        pytest.param(_area_disarm_state, ("!O01", "+O"), None, {}, None, id="Area.disarm +O keeps state"),
        # Outputs !Q: the handle's state becomes the read-back letter once the panel accepted the mode (a door
        # answering +Q is docs/protocol.md open item 6 **[bench]**).
        pytest.param(_door_temporal, ("!QD01T", "+Q"), OutputState.TEMPORAL, {}, None, id="d01_temporal"),
        # DMPPanel.set_output updates the live handle too; momentary, also as the 1.x letter "M", reads back O
        # ("Outputs ?WQ<sss>"). A refused mode leaves the handle as it was: the state changes only after +Q.
        pytest.param(
            _set_output_read_back, ("!Q001M", "+Q"), OutputState.OFF, {}, None, id="set_output-updates-handle"
        ),
        pytest.param(
            _set_output_refused_keeps_handle,
            ("!Q001S", "-Q"),
            OutputState.OFF,
            {},
            None,
            id="set_output -Q keeps the handle state (state only after +Q)",
        ),
        # Status tokens: -Q also refuses an alarm silence, with its own Remote Link text; it is not an output
        # command, so the base error.
        pytest.param(
            _silence,
            ("!Q000O", "-Q"),
            DMPCommandNAKError,
            {"code": NakCode.Q, "text": "Unable to silence alarm."},
            None,
            id="silence_nak",
        ),
        # User codes and profiles: a rejected page raises (no partial list); a foreign root is a desync.
        pytest.param(_profiles, ("?U000", "--"), DMPCommandRejectedError, {}, None, id="?U -> -- (get_user_profiles)"),
        pytest.param(_users, ("?P=0000", "*U----"), DMPInvalidResponseError, {}, None, id="?P= -> foreign *U"),
        # Programming pages: ?ZL<NNN> reads one zone; a rejected page raises.
        pytest.param(
            _zone_programming_5,
            ("?ZL005", _ZL_005),
            ([(5, ZoneType.NIGHT, "FRONT")], 0, [5]),
            {},
            None,
            id="zone-programming-ZL005 (?ZL<NNN>)",
        ),
        pytest.param(
            _zone_programming_5, ("?ZL005", "--"), DMPCommandRejectedError, {}, None, id="?ZL -> -- (?ZL<NNN>)"
        ),
        pytest.param(
            _zone_programming_5,
            ("?ZL005", _ZL_005.replace("005", "007", 1)),
            DMPInvalidResponseError,
            {},
            None,
            id="?ZL005 answered with zone 7's row (?ZL<NNN> returns zone NNN's row)",
        ),
        pytest.param(
            _zone_programming_5,
            ("?ZL005", _ZL_005.replace("005NT", "007ZZ", 1)),
            DMPInvalidResponseError,
            {},
            None,
            id="?ZL005 answered with zone 7's malformed row (?ZL<NNN> returns zone NNN's row)",
        ),
        pytest.param(
            _zone_programming_15,
            None,
            ([], 0, []),
            {},
            ("?ZL015",),
            id="zone-programming-no-slot (?ZL<NNN>: a number with no zone slot, 015 with 8 devices, has no row)",
        ),
        pytest.param(
            _zone_programming_5,
            None,
            ([(5, ZoneType.UNUSED, "")], 0, []),
            {},
            ("?ZL005",),
            id="zone-programming-unprogrammed (?ZL<NNN>: an unprogrammed zone reads type UN)",
        ),
        # ?ZF: only a -- past the first request below 17 is the short reply; a rejected ?ZF01 raises.
        pytest.param(
            _devices, ("?ZF01", "--"), DMPCommandRejectedError, {}, None, id="?ZF01 -> -- (?ZF<NN> device setup)"
        ),
        # Door access !J<NN>: answered by the fake (8 devices): +J for door 1, -JA for door 9.
        pytest.param(_door_1, None, None, {}, ("!J01",), id="door-access-J (Door access !J<NN>)"),
        pytest.param(
            _door_9,
            None,
            DMPCommandNAKError,
            {"code": NakCode.JA, "text": "Unable to send door access.", "command": "door_access"},
            ("!J09",),
            id="door-access-JA (Door access !J<NN>: above the device count)",
        ),
        # Keypad message !M<NN><LL><text>: LL is the unpadded length, the text upper-case padded to 16.
        pytest.param(
            _keypad_hello, None, None, {}, ("!M0105HELLO" + " " * 11,), id="keypad-message-M (Keypad message)"
        ),
        pytest.param(
            _keypad_clear, None, None, {}, ("!M0201^" + " " * 15,), id="keypad-clear (Keypad message: ^ clears)"
        ),
        # Set time !D: no offset code given -> read ?EM first and echo its zz (05) for no shift; Sunday = 1.
        pytest.param(
            _set_clock_echo,
            None,
            None,
            {},
            ("?EMS0000000001", "!D120509120626105"),
            id="set-time-sunday-w1 (Set time !D: zz echoed from ?EM)",
        ),
        pytest.param(
            _set_clock_offset_3,
            None,
            None,
            {},
            ("!D120509120626103",),
            id="set-time-offset-given (Set time !D: zz 03 vs the panel's 05, so a real panel writes 2 h earlier)",
        ),
        pytest.param(
            _set_clock_saturday,
            None,
            None,
            {},
            ("!D810000120526705",),
            id="set-time-saturday-w7 (Set time !D: 13:00 -> 81, Saturday = 7)",
        ),
        # Writes (hazardous), answered by the fake: write_user reads every user (duplicate check), then !P= -> +P;
        # !U -> +U; Do not send > !E009: +E forgiven, -E refused [L].
        pytest.param(
            _write_user,
            None,
            None,
            {},
            ("?P=0000", "?P=0002", "!P=" + _NEW_USER_ROW + "----"),
            id="write-user-P (Writes: !P= -> +P)",
        ),
        # A user that cannot be encoded or validated is refused before the ?P= scan: nothing is sent.
        pytest.param(_write_user_bad_pin, None, DMPInvalidParameterError, {}, None, id="write-user-bad-pin (no scan)"),
        pytest.param(
            _write_profile, None, None, {}, ("!U" + _NEW_PROFILE_ROW + "---",), id="write-profile-U (Writes: !U -> +U)"
        ),
        pytest.param(_forgive_user, None, None, {}, ("!E00910001",), id="forgive-user-E (!E009<p><uuuu> -> +E)"),
        # delete_user reads the user's row first: no row for it (or user 0, never a user) writes nothing.
        pytest.param(
            _delete_user_5, None, DMPInvalidParameterError, {}, ("?P=0005",), id="delete-user-no-such-user (?P=0005)"
        ),
        pytest.param(_delete_user_0, None, DMPInvalidParameterError, {}, None, id="delete-user-0 (users 0001-9999)"),
        pytest.param(
            _forgive_user,
            ("!E00910001", "-E"),
            DMPCommandNAKError,
            {"code": NakCode.E, "command": "forgive_user"},
            None,
            id="forgive-user-refused (!E009 -> -E [L]: Remote Link's failure text; v213 emits only +E)",
        ),
        # Get time / event history: a refused clock read or window raises under its own name; no ?EI is sent.
        pytest.param(
            _get_clock,
            ("?EMS0000000001", "--"),
            DMPCommandRejectedError,
            {"command": "get_clock"},
            None,
            id="?EMS0000000001 -> -- (get_clock)",
        ),
        pytest.param(
            _event_history,
            ("?EMS0006000000", "--"),
            DMPCommandRejectedError,
            {"command": "event_window"},
            None,
            id="?EM -> -- (get_event_history)",
        ),
        pytest.param(
            _users,
            ("?P=0000", "*P=" + KAT_ROWS[1].row),
            DMPInvalidResponseError,
            {},
            None,
            id="?P= page without its ---- fill",
        ),
        pytest.param(
            _silence_and_door,
            None,
            None,
            {},
            ("!Q000O", "!QD01S", "!QD01O"),
            id="silence-and-door (bench item 6: !Q000O and !QD01S answered +Q)",
            marks=pytest.mark.bench,
        ),
    ],
)
async def test_command_outcomes(
    panel_target: PanelTarget,
    *,
    action: Action,
    script: tuple[str, str | None] | None,
    expected: object,
    fields: dict[str, object],
    sent: tuple[str, ...] | None,
) -> None:
    fake = panel_target.fake
    # Hazardous rows (set_clock, the writes, forgive) run on the fake only: on the bench panel the @hazardous gate
    # refuses them, whatever the row's marks (bench writes go through bench(hazardous=True) tests).
    panel = DMPPanel(port=panel_target.port, timeout=2.0, allow_hazardous=panel_target.fake is not None)
    await panel.connect(panel_target.host, panel_target.account, panel_target.key)
    try:
        if fake is not None and script is not None:
            request_body, reply = script
            if reply is None:
                fake.drop()
            else:
                fake.script(request_body, reply)
        if isinstance(expected, type) and issubclass(expected, Exception):
            with pytest.raises(expected) as caught:
                await action(panel)
            assert type(caught.value) is expected
            assert {name: getattr(caught.value, name) for name in fields} == fields
        else:
            assert await action(panel) == expected
        requests = () if fake is None else fake.requests[CONNECT_FRAMES:]
    finally:
        await panel.disconnect()
    if fake is not None:
        # One request per command, never a retry; a dropped connection never receives it.
        bodies = sent or (() if script is None or script[1] is None else (script[0],))
        assert list(requests) == [f"@    1{body}\r".encode() for body in bodies]
