"""MQTT command payloads: the command names, their arguments and the ``DMPPanel`` method each one calls.

Pure (no I/O), so the fuzz target imports it. The payload's shape (size, JSON, ``id``, exact key types) is
checked by :mod:`pydmp.mqtt._payload`; ranges and widths are the panel method's: its ``CommandSpec.build``
raises ``DMPInvalidParameterError`` before a byte is sent.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from .. import ArmResult, OutputState
from ..model.state import OUTPUT_COMMAND_MODES
from ._payload import (
    MAX_PAYLOAD,
    PAYLOAD_FIELD,
    CommandPayloadError,
    Fields,
    decode,
    flag,
    int_list,
    integer,
    only,
    valid_id,
)

__all__ = [
    "BINDINGS",
    "MAX_PAYLOAD",
    "NOT_EXPOSED",
    "PAYLOAD_FIELD",
    "Binding",
    "CommandName",
    "CommandPayloadError",
    "Invocation",
    "PanelCall",
    "PanelResult",
    "ParsedCommand",
    "parse_command",
    "request_id_of",
]

_MODES: Final[Mapping[str, OutputState]] = {mode.name.lower(): mode for mode in OUTPUT_COMMAND_MODES}
"""``output_set`` modes by payload name (``off``, ``steady``, ``pulse``, ``momentary``, ``temporal``)."""


class CommandName(StrEnum):
    """Every command topic level ``<base>/command/<name>``."""

    ARM = "arm"
    DISARM = "disarm"
    ZONE_BYPASS = "zone_bypass"
    ZONE_RESTORE = "zone_restore"
    OUTPUT_SET = "output_set"
    SENSOR_RESET = "sensor_reset"
    DOOR_ACCESS = "door_access"
    SILENCE_ALARM = "silence_alarm"
    SET_CLOCK = "set_clock"


type PanelResult = ArmResult | None
type PanelCall = Callable[..., Awaitable[PanelResult]]
"""A bound ``DMPPanel`` method, after the dispatcher's tier gate."""
type Invocation = Callable[[PanelCall], Awaitable[PanelResult]]
"""Calls the gated method it is given with the arguments its parser checked."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ParsedCommand:
    """A command whose payload passed the shape checks.

    Attributes:
        name: The command.
        invoke: Calls the gated panel method with the checked arguments.
        request_id: The payload's ``id``, echoed in the result.
    """

    name: CommandName
    invoke: Invocation
    request_id: str | None


type Prepare = Callable[[Fields], Invocation]


@dataclass(frozen=True, slots=True, kw_only=True)
class Binding:
    """One command: the ``DMPPanel`` method the dispatcher gates and calls, and its payload parser.

    Attributes:
        name: The command.
        method: Name of the ``DMPPanel`` member; its tier decides the gate, and only it reaches ``prepare``'s
            invocation.
        prepare: Checks the payload's keys and returns the invocation.
    """

    name: CommandName
    method: str
    prepare: Prepare


def _with(*args: object, **kwargs: object) -> Invocation:
    """The invocation calling the gated method with exactly these (checked) arguments."""

    async def invoke(method: PanelCall) -> PanelResult:
        return await method(*args, **kwargs)

    return invoke


def _no_args(fields: Fields) -> Invocation:
    only(fields)
    return _with()


def _number(key: str) -> Prepare:
    def prepare(fields: Fields) -> Invocation:
        only(fields, key)
        return _with(integer(fields, key))

    return prepare


def _areas(fields: Fields) -> Invocation:
    only(fields, "areas")
    return _with(int_list(fields, "areas"))


def _arm(fields: Fields) -> Invocation:
    only(fields, "areas", "bypass", "force", "instant")
    return _with(
        int_list(fields, "areas"),
        bypass_faulted=flag(fields, "bypass"),
        force_arm=flag(fields, "force"),
        instant=flag(fields, "instant"),
    )


def _output(fields: Fields) -> Invocation:
    only(fields, "output", "mode")
    selector = fields.get("output")
    if isinstance(selector, bool) or not isinstance(selector, int | str):
        raise CommandPayloadError("output", "an integer or a selector string")
    name = fields.get("mode")
    mode = _MODES.get(name) if isinstance(name, str) else None
    if mode is None:
        raise CommandPayloadError("mode", " or ".join(sorted(_MODES)))
    return _with(selector, mode)


def _set_clock(fields: Fields) -> Invocation:
    only(fields, "time")
    text = fields.get("time")
    try:
        when = datetime.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        when = None
    if when is None:
        raise CommandPayloadError("time", "ISO-8601 local time")
    return _with(when)


BINDINGS: Final[Mapping[CommandName, Binding]] = {
    binding.name: binding
    for binding in (
        Binding(name=CommandName.ARM, method="arm_areas", prepare=_arm),
        Binding(name=CommandName.DISARM, method="disarm_areas", prepare=_areas),
        Binding(name=CommandName.ZONE_BYPASS, method="bypass_zone", prepare=_number("zone")),
        Binding(name=CommandName.ZONE_RESTORE, method="restore_zone", prepare=_number("zone")),
        Binding(name=CommandName.OUTPUT_SET, method="set_output", prepare=_output),
        Binding(name=CommandName.SENSOR_RESET, method="sensor_reset", prepare=_no_args),
        Binding(name=CommandName.DOOR_ACCESS, method="door_access", prepare=_number("door")),
        Binding(name=CommandName.SILENCE_ALARM, method="silence_alarm", prepare=_no_args),
        Binding(name=CommandName.SET_CLOCK, method="set_clock", prepare=_set_clock),  # hazardous
    )
}
"""Every command a broker client may send, by name."""

NOT_EXPOSED: Final[Mapping[str, str]] = {
    "write_user": "@sensitive: carries or reads user codes",
    "delete_user": "@sensitive: carries or reads user codes",
    "write_profile": "grants arm/disarm rights; no MQTT payload schema for UserProfile",
    "forgive_user": "firmware reading: volatile mask clear (do not expose)",
}
"""Hazardous ``DMPPanel`` members with no command, and why (``tests/test_safety.py`` row ``mqtt-bindings``)."""


def request_id_of(payload: bytes) -> str | None:
    """Return the payload's ``id`` when it is valid, else ``None``; never raises (for a ``busy`` result).

    Args:
        payload: A command payload.

    Returns:
        The ``id``, or ``None``.
    """
    try:
        return valid_id(decode(payload))
    except CommandPayloadError:
        return None


def parse_command(name: str, payload: bytes) -> ParsedCommand:
    """Check a command payload's shape and bind its arguments.

    Args:
        name: The command topic level, e.g. ``"arm"``.
        payload: The message payload; empty means ``{}``.

    Returns:
        The parsed command.

    Raises:
        CommandPayloadError: If ``name`` is no command, or the payload is too large, not UTF-8 JSON, not an
            object, or has a duplicate, unknown, missing or mistyped key (also a ``DMPInvalidParameterError``).
    """
    if name not in BINDINGS:
        raise CommandPayloadError("command", "a command name")
    command = CommandName(name)
    fields = decode(payload)
    request_id = valid_id(fields)
    if request_id is None and "id" in fields:
        raise CommandPayloadError("id", "1-64 of A-Z a-z 0-9 . _ : -")
    try:
        invoke = BINDINGS[command].prepare(fields)
    except CommandPayloadError as exc:
        raise CommandPayloadError(exc.field, exc.rule, request_id=request_id) from None
    return ParsedCommand(name=command, invoke=invoke, request_id=request_id)
