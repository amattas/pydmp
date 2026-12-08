"""The allow-list: every command pydmp may send, one frozen :class:`CommandSpec` each.

Each spec cites its docs/protocol.md section. Nothing outside this module describes a sendable body;
commands the reference lists under "Do not send" or "Not for general use" have no spec, so they cannot
be built.
"""

from typing import Final

from ..exceptions import DMPInvalidParameterError
from ..model.state import OUTPUT_COMMAND_MODES
from .fields import AreaList, Choice, Digits, Flag, Key8, OutputSelector
from .replies import Ack, Data, KeepAlive, LoginAccepted, LoginRefused, SessionClosed
from .spec import CommandSpec, CursorGroup, Request

_AREAS: Final = AreaList()
_ZONE: Final = Digits("zone", 3, 1, 999)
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
    USER_CODES,
    USER_PROFILES,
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
