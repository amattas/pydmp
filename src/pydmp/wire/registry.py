"""The allow-list: every command pydmp may send, one frozen :class:`CommandSpec` each.

Each spec cites its docs/protocol.md section. Nothing outside this module describes a sendable body;
commands the reference lists under "Do not send" or "Not for general use" have no spec, so they cannot
be built.
"""

from typing import Final

from ..exceptions import DMPInvalidParameterError
from ..model.state import OUTPUT_COMMAND_MODES
from .fields import AreaList, Choice, Digits, Flag, Hour12, Key8, OutputSelector, Row, Text, calendar_date
from .replies import Ack, Data, KeepAlive, LoginAccepted, LoginRefused, SessionClosed
from .spec import CommandSpec, CursorGroup, Request, Tier

_AREAS: Final = AreaList()
_ZONE: Final = Digits("zone", 3, 1, 999)
_KEYPAD_TEXT: Final = 16
"""Keypad text width, and the keypad-bus capacity (docs/protocol.md "Panel prerequisites and limits")."""
_KEYPAD: Final = Digits("keypad", 2, 1, _KEYPAD_TEXT)
_ACK: Final = frozenset({Ack})
_DATA: Final = frozenset({Data})


def _codes(*codes: str) -> frozenset[str]:
    return frozenset(codes)


# Session commands
LOGIN: Final = CommandSpec(
    name="login",
    template="!V2{key}",
    fields=(Key8(),),
    sensitive=True,
    expects=frozenset({LoginAccepted, LoginRefused}),
)
"""Login ``!V2``: the key is compared as exactly 8 bytes, right-padded with spaces."""
LOGOUT: Final = CommandSpec(name="logout", template="!V0", expects=frozenset({SessionClosed}))
"""Logout ``!V0``."""
KEEP_ALIVE: Final = CommandSpec(name="keep_alive", template="!H", expects=frozenset({KeepAlive}))
"""Keep-alive ``!H``."""

# Status queries
VERSION: Final = CommandSpec(name="version", template="? ", expects=_DATA, reply_codes=_codes(" "))
"""Version ``? ``."""
IDENTITY: Final = CommandSpec(name="identity", template="?ZX1", expects=_DATA, reply_codes=_codes("ZX1"))
"""Identity ``?ZX1``."""
SYSTEM_STATUS: Final = CommandSpec(name="system_status", template="?WS", expects=_DATA, reply_codes=_codes("WS"))
"""System status ``?WS``."""
INVENTORY: Final = CommandSpec(
    name="inventory",
    template="?WX",
    cursor=CursorGroup.STATUS,
    timeout=60.0,
    expects=_DATA,
    reply_codes=_codes("WX"),
)
"""Inventory ``?WX``: slow, needs a long timeout; shares the ``?WA``/``?WB`` cursor ("Session")."""
AREA_STATUS: Final = CommandSpec(
    name="area_status",
    template="?WA{area}",
    fields=(Digits("area", 2, 1, 99),),
    cursor=CursorGroup.STATUS,
    expects=_DATA,
    reply_codes=_codes("WA"),
)
"""Areas ``?WA<aa>``: 2-digit start cursor 01-99, not an area capacity; there is no bare continuation.

The loop sends ``?WA<last+1>`` until the reply is exactly ``*WA--``, so ``?WA33`` follows area 32.
"""
ZONE_SCAN_START: Final = CommandSpec(
    name="zone_scan_start",
    template="?WB**Y{start}",
    fields=(Digits("start", 3, 1, 999),),
    cursor=CursorGroup.STATUS,
    expects=_DATA,
    reply_codes=_codes("WB"),
)
"""Zones ``?WB`` seed: all areas, 24-hour phase on, 3-digit start zone."""
ZONE_SCAN_NEXT: Final = CommandSpec(
    name="zone_scan_next",
    template="?WB",
    cursor=CursorGroup.STATUS,
    expects=_DATA,
    reply_codes=_codes("WB"),
)
"""Zones ``?WB`` bare continuation."""
OUTPUT_STATUS: Final = CommandSpec(
    name="output_status",
    template="?WQ{output}",
    fields=(OutputSelector(favorites=False),),
    expects=_DATA,
    reply_codes=_codes("WQ"),
)
"""Outputs ``?WQ<sss>``: 3-digit output or ``Dnn`` door; paged by re-sending the last selector
(docs/protocol.md open item 4 **[bench]**)."""

# Control commands
ARM: Final = CommandSpec(
    name="arm",
    template="!C{areas},{bypass}{force}{instant}",
    fields=(_AREAS, Flag("bypass"), Flag("force"), Flag("instant")),
    expects=_ACK,
    reply_codes=_codes("C", "CB", "CF", "CS", "CL"),
)
"""Arm ``!C``: concatenated 2-digit areas, then all three flags; instant-flag effect **[bench]** (open item 3)."""
DISARM: Final = CommandSpec(
    name="disarm",
    template="!O{areas}",
    fields=(_AREAS,),
    expects=_ACK,
    reply_codes=_codes("O"),
)
"""Disarm ``!O``: the trailing comma is optional and not sent."""
BYPASS_ZONE: Final = CommandSpec(
    name="bypass_zone",
    template="!X{zone}",
    fields=(_ZONE,),
    expects=_ACK,
    reply_codes=_codes("X"),
)
"""Zone bypass ``!X<ZZZ>``."""
RESTORE_ZONE: Final = CommandSpec(
    name="restore_zone",
    template="!Y{zone}",
    fields=(_ZONE,),
    expects=_ACK,
    reply_codes=_codes("Y"),
)
"""Zone reset ``!Y<ZZZ>``."""
SET_OUTPUT: Final = CommandSpec(
    name="set_output",
    template="!Q{output}{mode}",
    fields=(OutputSelector(favorites=True), Choice("mode", OUTPUT_COMMAND_MODES)),
    expects=_ACK,
    reply_codes=_codes("Q"),
)
"""Outputs ``!Q<SSS><M>``: the panel never rejects on ``M``, so the client validates it.

``Dnn`` on ``!Q`` is **[bench]** (open item 6).
"""
SILENCE_ALARM: Final = CommandSpec(name="silence_alarm", template="!Q000O", expects=_ACK, reply_codes=_codes("Q"))
"""Alarm silence ``!Q000O`` (Outputs ``!Q``; docs/protocol.md open item 6 **[bench]**): selector ``000`` is
reachable only through this fixed body."""
SENSOR_RESET: Final = CommandSpec(
    name="sensor_reset",
    template="!E{selector}",
    fields=(Choice("selector", frozenset({"001"})),),
    expects=_ACK,
    reply_codes=_codes("E"),
)
"""Sensor reset ``!E001``; every other ``!E`` selector is on the "Do not send" list."""
DOOR_ACCESS: Final = CommandSpec(
    name="door_access",
    template="!J{door}",
    fields=(Digits("door", 2, 1, 96),),
    expects=_ACK,
    reply_codes=_codes("J"),
)
"""Door access ``!J<NN>``: 2-digit door 01-96; ``!J00`` writes outside the door table, so it is unrepresentable."""
KEYPAD_MESSAGE: Final = CommandSpec(
    name="keypad_message",
    template="!M{keypad}{length}{text}",
    fields=(_KEYPAD, Digits("length", 2, 1, _KEYPAD_TEXT), Text("text", _KEYPAD_TEXT, forbidden="^")),
    expects=_ACK,
    reply_codes=_codes("M"),
)
"""Keypad message ``!M<NN><LL><text>``: keypad 01-16, ``LL`` the unpadded length, text upper-case padded to 16."""
KEYPAD_CLEAR: Final = CommandSpec(
    name="keypad_clear",
    template="!M{keypad}01^" + " " * (_KEYPAD_TEXT - 1),
    fields=(_KEYPAD,),
    expects=_ACK,
    reply_codes=_codes("M"),
)
"""Keypad message: ``^`` + 15 spaces clears the keypad's message.

``LL`` is sent as ``01``, the sentinel's unpadded length; v213 ignores ``LL`` (docs/protocol.md "Keypad message").
"""

# User codes and profiles
USER_CODES: Final = CommandSpec(
    name="user_codes",
    template="?P={user}",
    fields=(Digits("user", 4, 0, 9999),),
    sensitive=True,
    expects=_DATA,
    reply_codes=_codes("P="),
)
"""``?P=<NNNN>`` user codes: 4-digit user number, wire limit 9999 ("Panel prerequisites and limits";
the loop ends at 9999)."""
USER_PROFILES: Final = CommandSpec(
    name="user_profiles",
    template="?U{profile}",
    fields=(Digits("profile", 3, 0, 100),),
    sensitive=True,
    expects=_DATA,
    reply_codes=_codes("U"),
)
"""``?U<NNN>`` profiles; never send above 100."""
WRITE_USER: Final = CommandSpec(
    name="write_user",
    template="!P={row}----",
    fields=(Row("row", "user"),),
    tier=Tier.HAZARDOUS,
    sensitive=True,
    expects=_ACK,
    reply_codes=_codes("P"),
)
"""User write ``!P=<row>----`` (Writes): one encoder-made ``?P=``-shaped row; hazardous, carries a code."""
WRITE_PROFILE: Final = CommandSpec(
    name="write_profile",
    template="!U{row}---",
    fields=(Row("row", "profile"),),
    tier=Tier.HAZARDOUS,
    sensitive=True,
    expects=_ACK,
    reply_codes=_codes("U"),
)
"""Profile write ``!U<row>---`` (Writes): one encoder-made ``?U``-shaped row; hazardous."""
FORGIVE_USER: Final = CommandSpec(
    name="forgive_user",
    template="!E0091{user}",
    fields=(Digits("user", 4, 1, 9999),),
    tier=Tier.HAZARDOUS,
    expects=_ACK,
    reply_codes=_codes("E"),
)
"""Forgive user ``!E009<p><uuuu>`` (Do not send): ``<p>`` is Remote Link's unpadded partition, sent as ``1`` (v213
ignores the byte); the user is 0001-9999, never ``0000`` (which clears every user). Hazardous."""

# Programming pages (read-only; the page letter is case-sensitive: ?Zi is not the sensitive ?ZI)
ZONE_PROGRAMMING: Final = CommandSpec(
    name="zone_programming",
    template="?ZL{zone}",
    fields=(Digits("zone", 3, 1, 999),),
    expects=_DATA,
    reply_codes=_codes("ZL"),
)
"""``?ZL<NNN>``: one zone's programming row (an unprogrammed zone reads type ``UN``)."""
ZONE_PROGRAMMING_LIST: Final = CommandSpec(
    name="zone_programming_list",
    template="?Zl{start}",
    fields=(Digits("start", 3, 1, 999),),
    expects=_DATA,
    reply_codes=_codes("Zl"),
)
"""``?Zl<NNN>``: programmed zones from ``NNN``, at most 2 per page."""
AREA_PROGRAMMING: Final = CommandSpec(
    name="area_programming",
    template="?Za{start}",
    fields=(Digits("start", 2, 1, 32),),
    expects=_DATA,
    reply_codes=_codes("Za"),
)
"""``?Za<NN>``: programmed areas from ``NN``, at most 6 per page."""
OUTPUT_PROGRAMMING: Final = CommandSpec(
    name="output_programming",
    template="?Zi{start}",
    fields=(Digits("start", 3, 1, 999),),
    expects=_DATA,
    reply_codes=_codes("Zi"),
)
"""``?Zi<NNN>``: outputs from output ``NNN`` (3 digits only; a ``Dnn``/``Fnn`` form is open item 7)."""
DEVICE_PROGRAMMING: Final = CommandSpec(
    name="device_programming",
    template="?ZF{start}",
    fields=(Digits("start", 2, 1, 96),),
    expects=_DATA,
    reply_codes=_codes("ZF"),
)
"""``?ZF<NN>``: devices from ``NN`` (01-96), at most 4 per page."""
OUTPUT_GROUP_PROGRAMMING: Final = CommandSpec(
    name="output_group_programming",
    template="?ZG{start}",
    fields=(Digits("start", 3, 1, 20),),
    expects=_DATA,
    reply_codes=_codes("ZG"),
)
"""``?ZG<NNN>``: output groups from ``NNN`` (001-020), up to a 150-byte page."""
KEY_FOB_PROGRAMMING: Final = CommandSpec(
    name="key_fob_programming",
    template="?ZK{start}",
    fields=(Digits("start", 3, 1, 999),),
    expects=_DATA,
    reply_codes=_codes("ZK"),
)
"""``?ZK<NNN>``: programmed key fobs from ``NNN``, at most 2 per page.

A fob's number is a zone number, so ``NNN`` takes the zone range 1-999 (docs/protocol.md "Programming pages
``?Z…``"); Remote Link places XR150/XR550 key fobs at zones 400-449, and the numbers a panel sends are
**[bench]** (open item 7).
"""
HOLIDAY_PROGRAMMING: Final = CommandSpec(
    name="holiday_programming",
    template="?ZH{half}",
    fields=(Choice("half", frozenset({"1", "2"})),),
    expects=_DATA,
    reply_codes=_codes("ZH1", "ZH2"),
)
"""``?ZH1``/``?ZH2``: holiday slots 1-20 or 21-40 (``?ZH``, not the ``?Zh`` open item)."""
OUTPUT_OPTIONS_PROGRAMMING: Final = CommandSpec(
    name="output_options_programming",
    template="?ZQ",
    fields=(),
    expects=_DATA,
    reply_codes=_codes("ZQ"),
)
"""``?ZQ``: the output options record."""

# Panel clock and event history
GET_CLOCK: Final = CommandSpec(
    name="get_clock",
    template="?EMS0000000001",
    cursor=CursorGroup.HISTORY,
    expects=_DATA,
    reply_codes=_codes("EM"),
)
"""Get time ``?EMS0000000001``: a pure clock read; it re-opens the session's event window, so it holds HISTORY."""
_MINUTES_AGO: Final = 65535
EVENT_WINDOW: Final = CommandSpec(
    name="event_window",
    template="?EM{buffer}{older}{newer}",
    fields=(
        Choice("buffer", frozenset({"S", "D"})),
        Digits("older", 5, 0, _MINUTES_AGO),
        Digits("newer", 5, 0, _MINUTES_AGO),
    ),
    cursor=CursorGroup.HISTORY,
    expects=_DATA,
    reply_codes=_codes("EM"),
)
"""Event window ``?EM<m><UUUUU><LLLLL>`` (``S`` standard or ``D`` door-access buffer; older, then newer bound in
minutes ago): answered with the window's count and the clock. It replaces the session's window, so it holds
HISTORY."""
EVENT_ROWS: Final = CommandSpec(
    name="event_rows",
    template="?EI{index}",
    fields=(Digits("index", 5, 0, 99999),),
    cursor=CursorGroup.HISTORY,
    expects=_DATA,
    reply_codes=_codes("EI"),
)
"""Event history ``?EI<NNNNN>``: the open window's rows from ``NNNNN``; paged with ``<last + 1>``."""
SET_CLOCK: Final = CommandSpec(
    name="set_clock",
    template="!D{hh}{mm}{ss}{month}{day}{yy}{w}{zz}",
    fields=(
        Hour12("hh"),
        Digits("mm", 2, 0, 59),
        Digits("ss", 2, 0, 59),
        Digits("month", 2, 1, 12),
        Digits("day", 2, 1, 31),
        Digits("yy", 2, 0, 99),
        Digits("w", 1, 1, 7),
        Digits("zz", 2, 0, 23),
    ),
    tier=Tier.HAZARDOUS,
    expects=_ACK,
    reply_codes=_codes("D"),
    check=calendar_date,
)
"""Set time ``!D``: hazardous; the panel answers ``+D`` to anything, so every field, the date and its weekday are
validated here."""

ALL_SPECS: Final[tuple[CommandSpec, ...]] = (
    LOGIN,
    LOGOUT,
    KEEP_ALIVE,
    VERSION,
    IDENTITY,
    SYSTEM_STATUS,
    INVENTORY,
    AREA_STATUS,
    ZONE_SCAN_START,
    ZONE_SCAN_NEXT,
    OUTPUT_STATUS,
    ARM,
    DISARM,
    BYPASS_ZONE,
    RESTORE_ZONE,
    SET_OUTPUT,
    SILENCE_ALARM,
    SENSOR_RESET,
    DOOR_ACCESS,
    KEYPAD_MESSAGE,
    KEYPAD_CLEAR,
    USER_CODES,
    USER_PROFILES,
    WRITE_USER,
    WRITE_PROFILE,
    FORGIVE_USER,
    ZONE_PROGRAMMING,
    ZONE_PROGRAMMING_LIST,
    AREA_PROGRAMMING,
    OUTPUT_PROGRAMMING,
    DEVICE_PROGRAMMING,
    OUTPUT_GROUP_PROGRAMMING,
    KEY_FOB_PROGRAMMING,
    HOLIDAY_PROGRAMMING,
    OUTPUT_OPTIONS_PROGRAMMING,
    GET_CLOCK,
    EVENT_WINDOW,
    EVENT_ROWS,
    SET_CLOCK,
)
"""Every spec above; a request whose spec is not one of these is never sent."""
REGISTERED_SPEC_IDS: Final[frozenset[int]] = frozenset(map(id, ALL_SPECS))
"""``id()`` of every :data:`ALL_SPECS` member: membership is identity, so a hand-built or value-equal copy fails."""


def require_registered(request: Request) -> str:
    """Check ``request`` against :data:`ALL_SPECS` and return the body to send.

    The stored body is not trusted: it is rendered again from the request's values through the spec's
    field validators and must match.

    Args:
        request: The request about to be sent.

    Returns:
        The validated body.

    Raises:
        DMPInvalidParameterError: If its spec is not a registry spec (by identity), its values are
            invalid, or its stored body does not match its values.
    """
    if id(request.spec) not in REGISTERED_SPEC_IDS:
        raise DMPInvalidParameterError(f"{request.spec.name}: not a registry command")
    body = request.spec._render(dict(request.values))  # noqa: SLF001 - the wire package's send gate
    if body != request.body:
        raise DMPInvalidParameterError(f"{request.spec.name}: body does not match its values")
    return body
