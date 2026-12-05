"""Frozen values read from the panel: one area, zone or output and the whole :class:`PanelSnapshot`."""

from dataclasses import dataclass
from typing import NewType, final

from .state import AreaState, OutputState, ZoneState

FirmwareLevel = NewType("FirmwareLevel", int)
"""The panel's firmware level from the version reply (``213`` for v213), which selects row layouts."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class AreaInfo:
    """One ``?WA`` area row (docs/protocol.md "Areas ``?WA<aa>``").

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
    """

    areas: tuple[AreaInfo, ...] = ()
    zones: tuple[ZoneInfo, ...] = ()
    outputs: tuple[OutputInfo, ...] = ()

    def to_dict(self, *, include_secrets: bool = False) -> dict[str, object]:
        """Return a JSON-serialisable mapping.

        Args:
            include_secrets: Passed to each value's ``to_dict``.

        Returns:
            ``{"areas": [...], "zones": [...], "outputs": [...]}``.
        """
        return {
            "areas": [area.to_dict(include_secrets=include_secrets) for area in self.areas],
            "zones": [zone.to_dict(include_secrets=include_secrets) for zone in self.zones],
            "outputs": [output.to_dict(include_secrets=include_secrets) for output in self.outputs],
        }
