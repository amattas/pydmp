"""Area handle."""

import logging
from typing import TYPE_CHECKING

from ..const.responses import (
    AREA_STATUS_ARMED_AWAY,
    AREA_STATUS_ARMED_STAY,
    AREA_STATUS_DISARMED,
)
from ..exceptions import DMPInvalidParameterError
from ..wire.fields import AREA_MAX

if TYPE_CHECKING:
    from .sender import CommandSender

_LOGGER = logging.getLogger(__name__)


class Area:
    """Represents a DMP area."""

    def __init__(self, panel: "CommandSender", number: int, name: str = "", state: str = "unknown") -> None:
        """Initialize area.

        Args:
            panel: Parent panel instance
            number: Area number (1-32)
            name: Area name
            state: Current area state

        Raises:
            DMPInvalidParameterError: If the number is outside 1-32.
        """
        if not 1 <= number <= AREA_MAX:
            raise DMPInvalidParameterError(f"Area number must be between 1 and {AREA_MAX}")

        self.panel = panel
        self.number = number
        self.name = name
        self._state = state

        _LOGGER.debug("Area %s initialized: %s", number, name)

    @property
    def state(self) -> str:
        """Get current state."""
        return self._state

    def update_state(self, state: str, name: str | None = None) -> None:
        """Update area state from status response.

        Args:
            state: New state
            name: Updated name (optional)
        """
        old_state = self._state
        self._state = state
        if name:
            self.name = name

        if old_state != state:
            _LOGGER.info("Area %s state changed: %s → %s", self.number, old_state, state)

    @property
    def is_armed(self) -> bool:
        """Check if area is armed (any armed state)."""
        return self._state in (AREA_STATUS_ARMED_AWAY, AREA_STATUS_ARMED_STAY)

    @property
    def is_disarmed(self) -> bool:
        """Check if area is disarmed."""
        return self._state == AREA_STATUS_DISARMED

    async def arm(
        self,
        bypass_faulted: bool = False,  # noqa: FBT001, FBT002 - 1.x positional call shape
        force_arm: bool = False,  # noqa: FBT001, FBT002 - 1.x positional call shape
        instant: bool | None = None,  # noqa: FBT001 - 1.x positional call shape
    ) -> None:
        """Arm area.

        Args:
            bypass_faulted: Bypass faulted zones (default: False)
            force_arm: Force arm bad zones (default: False)
            instant: Remove entry/exit delays; None sends N, like False. Its effect depends on the panel's
                Instant Arm option (**[bench]**, docs/protocol.md open item 3).

        Raises:
            DMPArmRefusedError: If faulted zones stopped the arm.
            DMPAreaError: If the panel refuses the command.
            DMPCommandRejectedError: If the panel answers ``--`` (a status gate whose meaning is not
                established, **[bench]**, docs/protocol.md open item 3).
            DMPConnectionError: If not connected, or the connection fails.
        """
        _LOGGER.info(
            "Arming area %s (bypass=%s, force=%s, instant=%s)",
            self.number,
            bypass_faulted,
            force_arm,
            instant,
        )
        await self.panel.arm_areas([self.number], bypass_faulted=bypass_faulted, force_arm=force_arm, instant=instant)
        self._state = "arming"
        _LOGGER.info("Area %s arm command sent", self.number)

    async def disarm(self) -> None:
        """Disarm area.

        Note: User code validation is typically done at the application level,
        not sent to the panel in the protocol.

        Raises:
            DMPAreaError: If the panel refuses the command.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
        """
        _LOGGER.info("Disarming area %s", self.number)
        await self.panel.disarm_areas([self.number])
        self._state = "disarming"
        _LOGGER.info("Area %s disarm command sent", self.number)

    async def get_state(self) -> str:
        """Get current state from panel.

        Returns:
            Current area state
        """
        await self.panel.update_status()
        return self._state

    def __repr__(self) -> str:
        """String representation."""
        return f"<Area {self.number}: {self.name} ({self._state})>"

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable representation of the area."""
        return {
            "number": self.number,
            "name": self.name,
            "state": self.state,
            "is_armed": self.is_armed,
            "is_disarmed": self.is_disarmed,
        }
