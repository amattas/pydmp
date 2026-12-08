"""Frozen values read from the panel: one area, zone or output and the whole :class:`PanelSnapshot`."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import NewType, final

from .state import AreaState, OutputState, SystemItemState, ZoneState

FirmwareLevel = NewType("FirmwareLevel", int)
"""The panel's firmware level from the version reply (``213`` for v213), which selects row layouts."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class PanelIdentity:
    """What the panel reports about itself (docs/protocol.md "Version ``? ``", "Identity ``?ZX1``").

    Attributes:
        mac: The MAC address, 12 lowercase hex digits: pydmp's canonical form (``?ZX1`` sends uppercase, and
            the case of SDDP's ``Host`` is unconfirmed **[bench]**, docs/protocol.md "Discovery (SDDP)"), so
            compare MACs case-insensitively.
        serial: The serial number, 8 uppercase hex digits.
        model: The model token of the version reply, e.g. ``"X150"`` (not the SDDP ``"XR150"``).
        firmware_level: The firmware level, e.g. ``213``.
        build_date: The firmware build date.
    """

    mac: str
    serial: str
    model: str
    firmware_level: FirmwareLevel
    build_date: date

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; the identity carries no secret.

        Returns:
            The fields, the build date in ISO format.
        """
        del include_secrets
        return {
            "mac": self.mac,
            "serial": self.serial,
            "model": self.model,
            "firmware_level": self.firmware_level,
            "build_date": self.build_date.isoformat(),
        }


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SystemStatus:
    """The ``?WS`` system items (docs/protocol.md "System status ``?WS``"); ``None`` is an item not used.

    Attributes:
        telephone_line_1: Telephone line 1 (``None`` when no dialer path is programmed).
        ac_power: AC power.
        battery: Battery.
        tamper: Tamper.
        printer: Printer.
        wireless: Wireless (``None`` when wireless is not enabled).
        telephone_line_2: Telephone line 2 (``None`` when no dialer path is programmed).
    """

    telephone_line_1: SystemItemState | None = None
    ac_power: SystemItemState | None = None
    battery: SystemItemState | None = None
    tamper: SystemItemState | None = None
    printer: SystemItemState | None = None
    wireless: SystemItemState | None = None
    telephone_line_2: SystemItemState | None = None

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; the status carries no secret.

        Returns:
            Each item's wire letter (``"N"`` or ``"T"``), or ``None`` when not used.
        """
        del include_secrets
        items = (
            ("telephone_line_1", self.telephone_line_1),
            ("ac_power", self.ac_power),
            ("battery", self.battery),
            ("tamper", self.tamper),
            ("printer", self.printer),
            ("wireless", self.wireless),
            ("telephone_line_2", self.telephone_line_2),
        )
        return {name: None if state is None else state.value for name, state in items}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Inventory:
    """Counts of programmed objects from ``?WX`` (docs/protocol.md "Inventory ``?WX``"), not capacities.

    Attributes:
        areas: Programmed areas.
        zones: Programmed zones.
        users: Programmed users.
        unlabelled: The reply's last two counts, whose meaning the reference does not name.
    """

    areas: int
    zones: int
    users: int
    unlabelled: tuple[int, int]

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; the inventory carries no secret.

        Returns:
            The counts, ``unlabelled`` as a list.
        """
        del include_secrets
        return {
            "areas": self.areas,
            "zones": self.zones,
            "users": self.users,
            "unlabelled": list(self.unlabelled),
        }


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class PanelClock:
    """The panel's clock from ``?EM`` (docs/protocol.md "Get time / event history ``?EM`` ``?EI``").

    Attributes:
        local_time: The panel's wall-clock time, naive: the panel has no time zone.
        weekday: The day of the week as the panel stores it, 1-7 with Sunday = 1 (not recomputed from the date).
        offset_code: The hour-offset code ``zz``, 0-23; ``set_clock`` echoes it for no shift ("Set time ``!D``").
    """

    local_time: datetime
    weekday: int
    offset_code: int

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; the clock carries no secret.

        Returns:
            The fields, the local time in ISO format.
        """
        del include_secrets
        return {"local_time": self.local_time.isoformat(), "weekday": self.weekday, "offset_code": self.offset_code}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class AreaInfo:
    """One ``?WA`` area row (docs/protocol.md "Areas ``?WA<aa>``").

    Row layout and flag positions: XR150 v213 **[F]** (docs/protocol.md "Scope": other firmware levels
    return narrower rows; unverified).

    Attributes:
        number: Area number, 1-32.
        name: Area name.
        state: Armed or disarmed.
        in_alarm: The alarm status flag is ``Y``.
        in_schedule: The schedule status flag is ``Y``.
        late: The late status flag is ``Y``.
    """

    number: int
    name: str
    state: AreaState
    in_alarm: bool
    in_schedule: bool
    late: bool

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; an area carries no secret.

        Returns:
            The fields, the state as its wire letter.
        """
        del include_secrets
        return {
            "number": self.number,
            "name": self.name,
            "state": self.state.value,
            "in_alarm": self.in_alarm,
            "in_schedule": self.in_schedule,
            "late": self.late,
        }


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ZoneInfo:
    """One ``?WB`` zone record (docs/protocol.md "Zones ``?WB``").

    Attributes:
        number: Zone number, 1-999.
        name: Zone name (may be empty).
        state: Zone status letter.
    """

    number: int
    name: str
    state: ZoneState

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; a zone carries no secret.

        Returns:
            The fields, the state as its wire letter.
        """
        del include_secrets
        return {"number": self.number, "name": self.name, "state": self.state.value}


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class OutputInfo:
    """One ``?WQ`` output row (docs/protocol.md "Outputs ``?WQ<sss>``").

    Attributes:
        selector: The row's selector: 3 digits (``"001"``) or a door (``"D01"``).
        number: The output number, ``None`` for a door.
        name: Output name (empty for an unnamed output's 4-character row).
        state: The read-back letter.
    """

    selector: str
    number: int | None
    name: str
    state: OutputState

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Accepted for the value-type contract; an output carries no secret.

        Returns:
            The fields, the state as its wire letter.
        """
        del include_secrets
        return {
            "selector": self.selector,
            "number": self.number,
            "name": self.name,
            "state": self.state.value,
        }


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class PanelSnapshot:
    """What one ``DMPPanel.refresh()`` read: every enabled area, listed zone and listed output.

    Attributes:
        areas: Areas from the ``?WA`` scan, in panel order.
        zones: Zones from the complete ``?WB`` scan, in panel order (24-hour zones first).
        outputs: Outputs from the ``?WQ`` walk, in panel order (outputs, then doors).
        system: The ``?WS`` system items ``refresh()`` reads last; ``None`` when the read had no ``?WS``
            (``update_status()``, ``get_outputs()``).
    """

    areas: tuple[AreaInfo, ...] = ()
    zones: tuple[ZoneInfo, ...] = ()
    outputs: tuple[OutputInfo, ...] = ()
    system: SystemStatus | None = None

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Passed to each value's ``to_dict``.

        Returns:
            ``{"areas": [...], "zones": [...], "outputs": [...], "system": {...} or None}``.
        """
        return {
            "areas": [area.to_dict(include_secrets=include_secrets) for area in self.areas],
            "zones": [zone.to_dict(include_secrets=include_secrets) for zone in self.zones],
            "outputs": [output.to_dict(include_secrets=include_secrets) for output in self.outputs],
            "system": None if self.system is None else self.system.to_dict(include_secrets=include_secrets),
        }
