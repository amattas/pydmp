r"""``parse_s3_message``: an :class:`S3Message` to a typed :class:`ParsedEvent` (pure; never raises, never logs).

docs/protocol.md "Realtime events (Serial 3 / PC Log)": fields are ``\``-terminated sub-messages, ``t "XX``
type, ``z ddd"NAME`` zone, ``a ddd"NAME`` area, ``u ddddd"NAME`` user, ``v ddd"NAME`` device/output and
``e…`` qualifiers. Inside names ``\`` is sent as ``/`` and ``"`` as ``'``; that is one-way (a name may hold a
real ``/`` or ``'``), so names are kept as received, only their padding to 16 characters (a panel option)
stripped. ``Zs`` carries its system-message number in the type field.
"""

from enum import StrEnum
from typing import Final, NamedTuple

from ..const.events import (
    DMPAccessEvent,
    DMPArmingEvent,
    DMPEquipmentEvent,
    DMPEventType,
    DMPHolidayEvent,
    DMPQualifierEvent,
    DMPRealTimeStatusEvent,
    DMPScheduleEvent,
    DMPServiceUserEvent,
    DMPUserCodeEvent,
    DMPZoneEvent,
)
from ..const.strings import SYSTEM_MESSAGES
from .model import ParsedEvent, S3Message

__all__ = ["ParsedEvent", "parse_s3_message"]

_ZONE_EVENTS: Final = ("Za", "Zr", "Zt", "Zw", "Zx", "Zy", "Zb")
_CODE_ENUMS: Final[dict[DMPEventType, type[StrEnum]]] = {
    **{DMPEventType(category): DMPZoneEvent for category in _ZONE_EVENTS},
    DMPEventType.ARMING_STATUS: DMPArmingEvent,
    DMPEventType.REAL_TIME_STATUS: DMPRealTimeStatusEvent,
    DMPEventType.DOOR_ACCESS: DMPAccessEvent,
    DMPEventType.USER_CODES: DMPUserCodeEvent,
    DMPEventType.SCHEDULES: DMPScheduleEvent,
    DMPEventType.HOLIDAYS: DMPHolidayEvent,
    DMPEventType.EQUIPMENT: DMPEquipmentEvent,
    DMPEventType.SERVICE_CODE: DMPServiceUserEvent,
}
"""Category -> enum of its type codes ("Realtime events" table); any other category falls back to qualifiers."""
_MAX_DIGITS: Final = 5


class _Ref(NamedTuple):
    """One ``<key> number"NAME`` sub-message: the number text, its ``int`` and the name without padding."""

    text: str | None = None
    number: int | None = None
    name: str | None = None


def _as_int(text: str) -> int | None:
    """``int(text)`` when ``text`` is 1-5 ASCII digits (``u ddddd`` is the widest number), else ``None``.

    The bound also keeps ``int()`` from refusing a long digit run (CPython's 4300-digit limit), so the parse
    never raises.
    """
    return int(text) if len(text) <= _MAX_DIGITS and text.isascii() and text.isdecimal() else None


def _ref(fields: list[str], key: str) -> _Ref:
    """Read the first ``<key> number"NAME`` sub-message (the name is optional)."""
    prefix = f"{key} "
    for field in fields:
        if field.startswith(prefix):
            number, quote, name = field[len(prefix) :].partition('"')
            text = number.strip()
            return _Ref(text, _as_int(text), name.strip() if quote else None)
    return _Ref()


def _qualifiers(fields: list[str]) -> tuple[str, ...]:
    """The text of every ``e…`` sub-message after the ``e``, separator and opening quote removed."""
    return tuple(field[1:].lstrip(' "') for field in fields[1:] if field.startswith("e"))


def _category(definition: str) -> DMPEventType | None:
    try:
        return DMPEventType(definition)
    except ValueError:
        return None


def _code_enum(category: DMPEventType | None, type_code: str | None) -> StrEnum | None:
    """The type code as its category's enum (qualifiers for a category without one), or ``None``."""
    if category is None or not type_code:
        return None
    enum = _CODE_ENUMS.get(category, DMPQualifierEvent)
    try:
        return enum(type_code)
    except ValueError:
        return None


def parse_s3_message(msg: S3Message) -> ParsedEvent:
    """Convert a Serial 3 message into a :class:`ParsedEvent` with typed codes.

    Pure: it reads only ``msg``, changes no panel state and never raises for any :class:`S3Message`. Use
    ``DMPStatusServer.subscribe`` to receive parsed events directly.

    Args:
        msg: The message, as the listener built it from a frame (or built by hand).

    Returns:
        The event; sub-messages the category does not carry are ``None``.
    """
    category = _category(msg.definition)
    area, zone, device, user = (_ref(msg.fields, key) for key in "azvu")
    system_code = msg.type_code if category is DMPEventType.SYSTEM_MESSAGE else None
    return ParsedEvent(
        account=msg.account,
        category=category,
        type_code=msg.type_code,
        code_enum=_code_enum(category, msg.type_code),
        area=area.text,
        area_name=area.name,
        zone=zone.text,
        zone_name=zone.name,
        device=device.text,
        device_name=device.name,
        system_code=system_code,
        system_text=SYSTEM_MESSAGES.get(system_code) if system_code else None,
        fields=msg.fields,
        raw=msg.raw,
        area_number=area.number,
        zone_number=zone.number,
        user=user.number,
        user_name=user.name,
        qualifiers=_qualifiers(msg.fields),
        minutes_ago=msg.minutes_ago,
        is_replay=msg.minutes_ago > 0,
    )
