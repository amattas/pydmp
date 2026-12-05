"""Zone handle."""

import logging
from typing import TYPE_CHECKING

from ..const.responses import (
    ZONE_STATUS_BYPASSED,
    ZONE_STATUS_LOW_BATTERY,
    ZONE_STATUS_MISSING,
    ZONE_STATUS_NORMAL,
    ZONE_STATUS_OPEN,
    ZONE_STATUS_SHORT,
)
from ..exceptions import DMPInvalidParameterError, DMPZoneError
from ..wire import registry
from ..wire.replies import Nak

if TYPE_CHECKING:
    from .sender import CommandSender

_LOGGER = logging.getLogger(__name__)
_ZONE_MAX = 999


class Zone:
    """Represents a DMP zone."""

    def __init__(self, panel: "CommandSender", number: int, name: str = "", state: str = "unknown") -> None:
        """Initialize zone.

        Args:
            panel: Parent panel instance
            number: Zone number (1-999)
            name: Zone name
            state: Current zone state

        Raises:
            DMPInvalidParameterError: If the number is outside 1-999.
        """
        if not 1 <= number <= _ZONE_MAX:
            raise DMPInvalidParameterError("Zone number must be between 1 and 999")

        self.panel = panel
        self.number = number
        self.name = name
        self._state = state

        _LOGGER.debug("Zone %s initialized: %s", number, name)

    @property
    def state(self) -> str:
        """Get current state."""
        return self._state

    def update_state(self, state: str, name: str | None = None) -> None:
        """Update zone state from status response.

        Args:
            state: New state
            name: Updated name (optional)
        """
        old_state = self._state
        self._state = state
        if name:
            self.name = name

        if old_state != state:
            _LOGGER.info("Zone %s state changed: %s → %s", self.number, old_state, state)

    @property
    def is_open(self) -> bool:
        """Check if zone is open/tripped."""
        return self._state == ZONE_STATUS_OPEN

    @property
    def is_normal(self) -> bool:
        """Check if zone is normal (closed)."""
        return self._state == ZONE_STATUS_NORMAL

    @property
    def is_bypassed(self) -> bool:
        """Check if zone is bypassed."""
        return self._state == ZONE_STATUS_BYPASSED

    @property
    def has_fault(self) -> bool:
        """Check if zone has a fault."""
        return self._state in (
            ZONE_STATUS_SHORT,
            ZONE_STATUS_LOW_BATTERY,
            ZONE_STATUS_MISSING,
        )

    @property
    def formatted_number(self) -> str:
        """Get zero-padded 3-digit zone number."""
        return f"{self.number:03d}"

    async def bypass(self) -> None:
        """Bypass this zone.

        Raises:
            DMPZoneError: If the panel refuses the command.
        """
        _LOGGER.info("Bypassing zone %s", self.number)
        reply = await self.panel._send(registry.BYPASS_ZONE.build(zone=self.number))
        if isinstance(reply, Nak):
            raise DMPZoneError(registry.BYPASS_ZONE.name, reply)
        _LOGGER.info("Zone %s bypassed", self.number)

    async def restore(self) -> None:
        """Restore (un-bypass) this zone.

        Raises:
            DMPZoneError: If the panel refuses the command.
        """
        _LOGGER.info("Restoring zone %s", self.number)
        reply = await self.panel._send(registry.RESTORE_ZONE.build(zone=self.number))
        if isinstance(reply, Nak):
            raise DMPZoneError(registry.RESTORE_ZONE.name, reply)
        _LOGGER.info("Zone %s restored", self.number)

    async def get_state(self) -> str:
        """Get current state from panel.

        Returns:
            Current zone state
        """
        await self.panel.update_status()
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
