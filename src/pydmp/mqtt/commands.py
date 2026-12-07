"""MQTT command payloads: the command names, their shape checks and the ``DMPPanel`` method each one calls.

Pure (no I/O), so the fuzz target imports it. A payload is checked for JSON shape only: at most
``MAX_PAYLOAD`` bytes, UTF-8, one JSON object, no ``NaN``/``Infinity``, no duplicate or unknown key, exact
types (``true`` is not an integer). Ranges and widths are the panel method's: its ``CommandSpec.build``
raises ``DMPInvalidParameterError`` before a byte is sent. A shape error names the key and the rule, never a
value, and is raised ``from None`` so no ``json`` error quoting the document is chained to it.
"""

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final, override

from .. import ArmResult, DMPInvalidParameterError, OutputState
from ..model.state import OUTPUT_COMMAND_MODES

MAX_PAYLOAD: Final = 1024
"""Largest command payload in bytes; checked before decoding."""
PAYLOAD_FIELD: Final = "payload"
"""The ``field`` of an error about the payload as a whole (size, encoding, JSON, not an object)."""
_ID: Final = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_KEY: Final = re.compile(r"[A-Za-z0-9_]{1,32}")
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


class CommandPayloadError(DMPInvalidParameterError):
    """A command payload has the wrong shape.

    Attributes:
        field: The key at fault, or ``"payload"`` for the document as a whole; never a value.
        rule: What the key must be.
        request_id: The payload's valid ``id``, when it was read before the error.
    """

    def __init__(self, field: str, rule: str, *, request_id: str | None = None) -> None:
        """Create the error.

        Args:
            field: The key at fault (or ``"payload"``).
            rule: What it must be.
            request_id: The payload's ``id``, if already read.
        """
        self.field, self.rule, self.request_id = field, rule, request_id
        super().__init__(f"{field}: must be {rule}")

    @override
    def __reduce__(self) -> tuple[object, ...]:
        """Pickle with the field and rule, not the message.

        Returns:
            The reconstruction recipe (the ``id`` is not kept).
        """
        return type(self), (self.field, self.rule)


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


type Fields = Mapping[str, object]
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


def _key_name(key: str) -> str:
    return key if _KEY.fullmatch(key) else "<key>"


def _only(fields: Fields, *allowed: str) -> None:
    for key in fields:
        if key != "id" and key not in allowed:
            raise CommandPayloadError(_key_name(key), "absent (unknown key)")


def _int(fields: Fields, key: str) -> int:
    value = fields.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CommandPayloadError(key, "an integer")
    return value


def _flag(fields: Fields, key: str) -> bool:
    value = fields.get(key, False)
    if not isinstance(value, bool):
        raise CommandPayloadError(key, "true or false")
    return value


def _int_list(fields: Fields, key: str) -> list[int]:
    value = fields.get(key)
    if not isinstance(value, list) or not all(type(item) is int for item in value):
        raise CommandPayloadError(key, "a list of integers")
    return list(value)


def _no_args(fields: Fields) -> Invocation:
    _only(fields)

    async def invoke(method: PanelCall) -> PanelResult:
        return await method()

    return invoke


def _number(key: str) -> Prepare:
    def prepare(fields: Fields) -> Invocation:
        _only(fields, key)
        number = _int(fields, key)

        async def invoke(method: PanelCall) -> PanelResult:
            return await method(number)

        return invoke

    return prepare


def _areas(fields: Fields) -> Invocation:
    _only(fields, "areas")
    areas = _int_list(fields, "areas")

    async def invoke(method: PanelCall) -> PanelResult:
        return await method(areas)

    return invoke


def _arm(fields: Fields) -> Invocation:
    _only(fields, "areas", "bypass", "force", "instant")
    areas = _int_list(fields, "areas")
    bypass, force, instant = _flag(fields, "bypass"), _flag(fields, "force"), _flag(fields, "instant")

    async def invoke(method: PanelCall) -> PanelResult:
        return await method(areas, bypass_faulted=bypass, force_arm=force, instant=instant)

    return invoke


def _output(fields: Fields) -> Invocation:
    _only(fields, "output", "mode")
    selector = fields.get("output")
    if isinstance(selector, bool) or not isinstance(selector, int | str):
        raise CommandPayloadError("output", "an integer or a selector string")
    name = fields.get("mode")
    mode = _MODES.get(name) if isinstance(name, str) else None
    if mode is None:
        raise CommandPayloadError("mode", " or ".join(sorted(_MODES)))

    async def invoke(method: PanelCall) -> PanelResult:
        return await method(selector, mode)

    return invoke


def _set_clock(fields: Fields) -> Invocation:
    _only(fields, "time")
    text = fields.get("time")
    try:
        when = datetime.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        when = None
    if when is None:
        raise CommandPayloadError("time", "ISO-8601 local time")

    async def invoke(method: PanelCall) -> PanelResult:
        return await method(when)

    return invoke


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

NOT_EXPOSED: Final[Mapping[str, str]] = {}
"""Hazardous ``DMPPanel`` members with no command, and why (``tests/test_safety.py`` row ``mqtt-bindings``)."""


def _reject_constant(name: str) -> object:
    raise ValueError(name)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("duplicate key")
    return document


def _decode(payload: bytes) -> dict[str, object]:
    if len(payload) > MAX_PAYLOAD:
        raise CommandPayloadError(PAYLOAD_FIELD, f"at most {MAX_PAYLOAD} bytes")
    if not payload:
        return {}
    try:
        text = payload.decode("utf-8")
        document: object = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise CommandPayloadError(PAYLOAD_FIELD, "a UTF-8 JSON object") from None
    if not isinstance(document, dict):
        raise CommandPayloadError(PAYLOAD_FIELD, "a JSON object")
    return document


def _valid_id(fields: Fields) -> str | None:
    raw = fields.get("id")
    return raw if isinstance(raw, str) and _ID.fullmatch(raw) else None


def request_id_of(payload: bytes) -> str | None:
    """Return the payload's ``id`` when it is valid, else ``None``; never raises (for a ``busy`` result).

    Args:
        payload: A command payload.

    Returns:
        The ``id``, or ``None``.
    """
    try:
        return _valid_id(_decode(payload))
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
    fields = _decode(payload)
    request_id = _valid_id(fields)
    if request_id is None and "id" in fields:
        raise CommandPayloadError("id", "1-64 of A-Z a-z 0-9 . _ : -")
    try:
        invoke = BINDINGS[command].prepare(fields)
    except CommandPayloadError as exc:
        raise CommandPayloadError(exc.field, exc.rule, request_id=request_id) from None
    return ParsedCommand(name=command, invoke=invoke, request_id=request_id)
