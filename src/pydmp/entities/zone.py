"""Zone handle."""

import logging
from typing import TYPE_CHECKING, Final

from ..exceptions import DMPInvalidParameterError
from ..model.programming import ZoneType
from ..model.state import ZoneState, parse_state

if TYPE_CHECKING:
    from ..model.programming import ZoneProgramming
    from ..model.snapshot import ZoneInfo
    from .sender import CommandSender

_LOGGER = logging.getLogger(__name__)
_ZONE_MAX: Final = 999
_FAULTS: Final = frozenset({ZoneState.SHORT, ZoneState.LOW_BATTERY, ZoneState.MISSING})


class Zone:
    """A live DMP zone: number, name and ``?WB`` status letter, plus its commands.

    ``state`` is ``None`` until the panel was read (``DMPPanel.refresh()``).
    """

    def __init__(
        self, panel: "CommandSender", number: int, name: str = "", state: ZoneState | str | None = None
    ) -> None:
        """Initialize zone.

        Args:
            panel: Parent panel instance
            number: Zone number (1-999)
            name: Zone name
            state: Current zone state, a member or its wire letter (``None``: not read yet)

        Raises:
            DMPInvalidParameterError: If the number is outside 1-999 or the state letter is unknown.
        """
        if not 1 <= number <= _ZONE_MAX:
            raise DMPInvalidParameterError("Zone number must be between 1 and 999")

        self.panel = panel
        self.number = number
        self.name = name
        self._state = None if state is None else parse_state(ZoneState, state)
        self._zone_type: ZoneType | None = None

        _LOGGER.debug("Zone %s initialized: %s", number, name)

    @property
    def state(self) -> ZoneState | None:
        """The ``?WB`` status; ``None`` until the panel was read."""
        return self._state

    def update_state(self, state: ZoneState | str, name: str | None = None) -> None:
        """Update zone state from status response.

        Args:
            state: New state, a member or its wire letter (``N O S X L M -``)
            name: Updated name (optional)

        Raises:
            DMPInvalidParameterError: If the state letter is unknown.
        """
        old_state, self._state = self._state, parse_state(ZoneState, state)
        if name:
            self.name = name
        if old_state is not None and old_state != self._state:  # the first read is not a change
            _LOGGER.info("Zone %s state changed: %s → %s", self.number, old_state, self._state)

    def update_from(self, info: "ZoneInfo") -> None:
        """Take the state and name of one ``?WB`` record.

        Args:
            info: The zone as the panel reported it.
        """
        self.update_state(info.state, info.name)

    @property
    def zone_type(self) -> ZoneType | None:
        """The ``?ZL`` zone type; ``None`` until a zone programming page was read on this panel."""
        return self._zone_type

    def update_from_programming(self, record: "ZoneProgramming") -> None:
        """Take the type and name of one ``?ZL``/``?Zl`` row.

        Args:
            record: The zone's programming as the panel reported it.
        """
        self._zone_type = record.zone_type
        if record.name:
            self.name = record.name

    @property
    def is_open(self) -> bool:
        """Check if zone is open/tripped."""
        return self._state is ZoneState.OPEN

    @property
    def is_normal(self) -> bool:
        """Check if zone is normal (closed)."""
        return self._state is ZoneState.NORMAL

    @property
    def is_bypassed(self) -> bool:
        """Check if zone is bypassed."""
        return self._state is ZoneState.BYPASSED

    @property
    def has_fault(self) -> bool:
        """Check if zone has a fault (short, low battery or missing)."""
        return self._state in _FAULTS

    @property
    def formatted_number(self) -> str:
        """Get zero-padded 3-digit zone number."""
        return f"{self.number:03d}"

    async def bypass(self) -> None:
        """Bypass this zone.

        Raises:
            DMPZoneError: If the panel refuses the command.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
        """
        _LOGGER.info("Bypassing zone %s", self.number)
        await self.panel.bypass_zone(self.number)
        _LOGGER.info("Zone %s bypassed", self.number)

    async def restore(self) -> None:
        """Restore (un-bypass) this zone.

        Raises:
            DMPZoneError: If the panel refuses the command.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
        """
        _LOGGER.info("Restoring zone %s", self.number)
        await self.panel.restore_zone(self.number)
        _LOGGER.info("Zone %s restored", self.number)

    async def get_state(self) -> ZoneState | None:
        """Read areas and zones (``?WA`` + ``?WB``, the 1.x scope; no ``?WQ``) and return this zone's state.

        Returns:
            Current zone state

        Raises:
            DMPConnectionError: If not connected, or the connection fails.
            DMPCommandError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply cannot be decoded or a scan does not end within its bound.
        """
        await self.panel._read(full=False)  # noqa: SLF001 - the panel's area and zone read
        return self._state

    def __repr__(self) -> str:
        """String representation."""
        return f"<Zone {self.number}: {self.name} ({self._state})>"

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable representation of the zone."""
        return {
            "number": self.number,
            "name": self.name,
            "state": self.state,
            "is_open": self.is_open,
            "is_normal": self.is_normal,
            "is_bypassed": self.is_bypassed,
            "has_fault": self.has_fault,
        }
