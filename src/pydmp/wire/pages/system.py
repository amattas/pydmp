"""System pages: version ``? ``, identity ``?ZX1``, system status ``?WS``, inventory ``?WX`` and the ``?EM`` clock.

docs/protocol.md "Status queries" and "Get time / event history ``?EM`` ``?EI``". Each reply is one fixed-width row
declared as a :class:`~pydmp.wire.layouts.RowLayout` and decoded through :func:`~pydmp.wire.layouts.decode_row`; a
malformed reply raises ``DMPInvalidResponseError`` and never yields a value. Positions the reference marks "always
``-``" (``?WS`` 0-2, 4, 7, 10, 12) and the ``?WX`` ``000`` filler are not read, so a harmless variation there
cannot fail a refresh. Pure: nothing is logged.
"""

from collections.abc import Callable, Mapping
from datetime import date, datetime, time
from typing import Final

from ...exceptions import DMPInvalidResponseError
from ...model.snapshot import FirmwareLevel, Inventory, PanelClock, PanelIdentity, SystemStatus
from ...model.state import SystemItemState
from ..layouts import FieldSpec, RowLayout, decode_row
from ..replies import Data

_WS_ITEMS: Final = (
    ("telephone_line_1", 3),
    ("ac_power", 5),
    ("battery", 6),
    ("tamper", 8),
    ("printer", 9),
    ("wireless", 11),
    ("telephone_line_2", 13),
)
"""``?WS`` item and its 0-based position after ``*WS``."""

VERSION_ROW: Final = RowLayout(
    name="version",
    length=20,
    fields=(
        FieldSpec(name="firmware", start=0, width=3),
        FieldSpec(name="model", start=4, width=4),
        FieldSpec(name="build_date", start=8, width=8),
    ),
)
"""``* `` + version(3) + suffix(1) + model(4) + date(8, ``MM/DD/YY``) + data version(3) + 1 char."""
ZX1_ROW: Final = RowLayout(
    name="identity",
    length=20,
    fields=(FieldSpec(name="mac", start=0, width=12), FieldSpec(name="serial", start=12, width=8)),
)
"""``*ZX1`` + 12 hex (MAC) + 8 hex (serial)."""
WS_ROW: Final = RowLayout(
    name="system_status",
    length=14,
    fields=tuple(FieldSpec(name=name, start=position, width=1) for name, position in _WS_ITEMS),
)
"""``*WS`` + exactly 14 characters; only the item positions are read."""
WX_ROW: Final = RowLayout(
    name="inventory",
    length=19,
    fields=(
        FieldSpec(name="marker", start=0, width=1),
        FieldSpec(name="areas", start=1, width=2),
        FieldSpec(name="zones", start=3, width=3),
        FieldSpec(name="users", start=6, width=4),
        FieldSpec(name="unlabelled_1", start=10, width=3),
        FieldSpec(name="unlabelled_2", start=16, width=3),
    ),
)
"""``*WX`` + ``1`` + areas(2) + zones(3) + users(4) + count(3) + ``000`` + count(3)."""
EM_ROW: Final = RowLayout(
    name="get_time",
    length=20,
    fields=(
        FieldSpec(name="count", start=0, width=5),
        FieldSpec(name="hour", start=5, width=2),
        FieldSpec(name="minute", start=7, width=2),
        FieldSpec(name="second", start=9, width=2),
        FieldSpec(name="month", start=11, width=2),
        FieldSpec(name="day", start=13, width=2),
        FieldSpec(name="year", start=15, width=2),
        FieldSpec(name="weekday", start=17, width=1),
        FieldSpec(name="offset_code", start=18, width=2),
    ),
)
"""``+EM`` + count(5) + ``HHMMSS`` (24-hour) + ``MMDDYY`` + ``w`` + ``zz``, exactly 20 characters."""

_LETTERS: Final[Mapping[str, SystemItemState | None]] = {
    "N": SystemItemState.NORMAL,
    "R": SystemItemState.NORMAL,
    "T": SystemItemState.TROUBLE,
    "-": None,
}
"""``?WS`` letters: ``N`` or ``R`` normal, ``T`` trouble, ``-`` not used."""
_HEX_DIGITS: Final = frozenset("0123456789ABCDEF")
"""``?ZX1`` sends uppercase hex; anything else is a charset mismatch."""
_CENTURY: Final = 2000
_WEEKDAYS: Final = range(1, 8)
_OFFSET_CODES: Final = range(24)


def _count(text: str) -> int:
    """A fixed-width decimal count.

    Raises:
        ValueError: If ``text`` is not ASCII decimal digits.
    """
    if not (text.isascii() and text.isdigit()):
        raise ValueError("not a decimal count")
    return int(text)


def _hex(text: str) -> str:
    """Uppercase hex digits as sent.

    Raises:
        ValueError: If ``text`` has a character that is not an uppercase hex digit.
    """
    if not set(text) <= _HEX_DIGITS:
        raise ValueError("not hex digits")
    return text


def _mmddyy(text: str) -> date:
    """A ``MM/DD/YY`` date; two-digit years are 20YY (the firmware evidence is from 2021).

    Raises:
        ValueError: If ``text`` is not ``MM/DD/YY`` or not a calendar date.
    """
    if text[2:3] != "/" or text[5:6] != "/":
        raise ValueError("not MM/DD/YY")
    return date(_CENTURY + _count(text[6:8]), _count(text[0:2]), _count(text[3:5]))


def _letter(text: str) -> SystemItemState | None:
    """One ``?WS`` item.

    Raises:
        ValueError: If ``text`` is not ``N``, ``R``, ``T`` or ``-`` (garbage never reads as "not used").
    """
    try:
        return _LETTERS[text]
    except KeyError:
        raise ValueError("not a system status letter") from None


def _decode[T](data: Data, root: str, layout: RowLayout, build: Callable[[Mapping[str, str]], T]) -> T:
    """Decode the one-row reply ``data``, which must carry ``root``.

    Raises:
        DMPInvalidResponseError: If the root differs, the row does not fit ``layout`` or a field is malformed.
    """
    if data.root != root:
        raise DMPInvalidResponseError(f"{layout.name}: a reply with another root")
    return decode_row(data.payload, layout, build)


def _version(fields: Mapping[str, str]) -> tuple[FirmwareLevel, str, date]:
    return FirmwareLevel(_count(fields["firmware"])), fields["model"], _mmddyy(fields["build_date"])


def _zx1(fields: Mapping[str, str]) -> tuple[str, str]:
    return _hex(fields["mac"]).lower(), _hex(fields["serial"])


def _system_status(fields: Mapping[str, str]) -> SystemStatus:
    return SystemStatus(**{name: _letter(fields[name]) for name, _ in _WS_ITEMS})


def _inventory(fields: Mapping[str, str]) -> Inventory:
    if fields["marker"] != "1":
        raise ValueError("not a *WX1 reply")
    return Inventory(
        areas=_count(fields["areas"]),
        zones=_count(fields["zones"]),
        users=_count(fields["users"]),
        unlabelled=(_count(fields["unlabelled_1"]), _count(fields["unlabelled_2"])),
    )


def _em_header(fields: Mapping[str, str]) -> tuple[int, PanelClock]:
    weekday, offset_code = _count(fields["weekday"]), _count(fields["offset_code"])
    if weekday not in _WEEKDAYS or offset_code not in _OFFSET_CODES:
        raise ValueError("weekday or offset code out of range")
    day = date(_CENTURY + _count(fields["year"]), _count(fields["month"]), _count(fields["day"]))
    clock = time(_count(fields["hour"]), _count(fields["minute"]), _count(fields["second"]))
    local_time = datetime.combine(day, clock)
    return _count(fields["count"]), PanelClock(local_time=local_time, weekday=weekday, offset_code=offset_code)


def build_identity(version: Data, zx1: Data) -> PanelIdentity:
    """Combine the version and identity replies into the panel's identity.

    Args:
        version: The ``* `` reply to ``? ``.
        zx1: The ``*ZX1`` reply to ``?ZX1``.

    Returns:
        The identity; the MAC lowercased (pydmp's canonical form, see
        :class:`~pydmp.model.snapshot.PanelIdentity`), the serial as sent.

    Raises:
        DMPInvalidResponseError: If either reply is malformed (the message never carries the payload).
    """
    level, model, built = _decode(version, " ", VERSION_ROW, _version)
    mac, serial = _decode(zx1, "ZX1", ZX1_ROW, _zx1)
    return PanelIdentity(mac=mac, serial=serial, model=model, firmware_level=level, build_date=built)


def decode_system_status(data: Data) -> SystemStatus:
    """Decode the ``*WS`` reply to ``?WS``.

    Args:
        data: The reply.

    Returns:
        The system items; ``None`` for an item the panel does not use.

    Raises:
        DMPInvalidResponseError: If the reply is not exactly 14 characters or an item has an unknown letter.
    """
    return _decode(data, "WS", WS_ROW, _system_status)


def decode_inventory(data: Data) -> Inventory:
    """Decode the ``*WX1`` reply to ``?WX``.

    Args:
        data: The reply.

    Returns:
        The counts of programmed objects.

    Raises:
        DMPInvalidResponseError: If the reply is not 19 characters after ``*WX`` or a count is not decimal.
    """
    return _decode(data, "WX", WX_ROW, _inventory)


def decode_em_header(data: Data) -> tuple[int, PanelClock]:
    """Decode the ``+EM`` header that answers ``?EM`` (docs/protocol.md "Get time / event history ``?EM`` ``?EI``").

    Args:
        data: The reply (root ``EM``).

    Returns:
        The record count of the event window (0 for the pure clock read ``?EMS0000000001``) and the panel clock;
        the year is 2000 + ``YY``.

    Raises:
        DMPInvalidResponseError: If the root differs, the header is not exactly 20 characters, a field is not
            decimal, or the date, time, weekday (1-7) or offset code (0-23) is out of range.
    """
    return _decode(data, "EM", EM_ROW, _em_header)
