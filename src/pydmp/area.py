"""Area abstraction."""

import logging
from typing import TYPE_CHECKING, Any, cast

from .const.responses import (
    AREA_STATUS_ARMED_AWAY,
    AREA_STATUS_ARMED_STAY,
    AREA_STATUS_DISARMED,
)
from .exceptions import DMPAreaError, DMPInvalidParameterError
from .wire import registry
from .wire.fields import AREA_MAX

if TYPE_CHECKING:
    from .panel import DMPPanel
    from .panel_sync import DMPPanelSync

_LOGGER = logging.getLogger(__name__)


class Area:
    """Represents a DMP area."""

    def __init__(
        self,
        panel: "DMPPanel",
        number: int,
        name: str = "",
        state: str = "unknown",
    ):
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

        _LOGGER.debug(f"Area {number} initialized: {name}")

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
            _LOGGER.info(f"Area {self.number} state changed: {old_state} → {state}")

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
        bypass_faulted: bool = False,
        force_arm: bool = False,
        instant: bool | None = None,
    ) -> None:
        """Arm area.

        Args:
            bypass_faulted: Bypass faulted zones (default: False)
            force_arm: Force arm bad zones (default: False)
            instant: Request instant arm (takes effect only if the panel's Instant Arm option allows
                it; [bench], docs/protocol.md open item 3); None sends N, like False.

        Raises:
            DMPInvalidParameterError: If a flag is not a ``bool`` (``instant`` may also be ``None``),
                before anything is sent.
            DMPAreaError: If arm fails
        """
        instant_flag = False if instant is None else instant
        request = registry.ARM.build(areas=[self.number], bypass=bypass_faulted, force=force_arm, instant=instant_flag)
        try:
            _LOGGER.info(
                "Arming area %s (bypass=%s, force=%s, instant=%s)",
                self.number,
                bypass_faulted,
                force_arm,
                instant,
            )
            response = await self.panel._send_command(request)

            if response == "NAK":
                raise DMPAreaError(f"Panel rejected arm command for area {self.number}")

            self._state = "arming"
            _LOGGER.info("Area %s arm command sent", self.number)

        except Exception as e:
            raise DMPAreaError(f"Failed to arm area {self.number}: {e}") from e

    async def disarm(self) -> None:
        """Disarm area.

        Note: User code validation is typically done at the application level,
        not sent to the panel in the protocol.

        Raises:
            DMPAreaError: If disarm fails
        """
        request = registry.DISARM.build(areas=[self.number])
        try:
            _LOGGER.info("Disarming area %s", self.number)

            response = await self.panel._send_command(request)

            if response == "NAK":
                raise DMPAreaError(f"Panel rejected disarm command for area {self.number}")

            self._state = "disarming"
            _LOGGER.info("Area %s disarm command sent", self.number)

        except Exception as e:
            raise DMPAreaError(f"Failed to disarm area {self.number}: {e}") from e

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

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation of the area."""
        return {
            "number": self.number,
            "name": self.name,
            "state": self.state,
            "is_armed": self.is_armed,
            "is_disarmed": self.is_disarmed,
        }


class AreaSync:
    """Synchronous wrapper for Area."""

    def __init__(self, area: Area, panel_sync: "DMPPanelSync"):
        """Initialize sync area.

        Args:
            area: Async Area instance
            panel_sync: Sync panel instance
        """
        self._area = area
        self._panel_sync = panel_sync

    @property
    def number(self) -> int:
        """Get area number."""
        return self._area.number

    @property
    def name(self) -> str:
        """Get area name."""
        return self._area.name

    @property
    def state(self) -> str:
        """Get current state."""
        return self._area.state

    @property
    def is_armed(self) -> bool:
        """Check if area is armed."""
        return self._area.is_armed

    @property
    def is_disarmed(self) -> bool:
        """Check if area is disarmed."""
        return self._area.is_disarmed

    def arm_sync(self, bypass_faulted: bool = False, force_arm: bool = False) -> None:
        """Arm area (sync)."""
        self._panel_sync._run(self._area.arm(bypass_faulted, force_arm))

    def disarm_sync(self) -> None:
        """Disarm area (sync)."""
        self._panel_sync._run(self._area.disarm())

    def get_state_sync(self) -> str:
        """Get current state from panel (sync)."""
        return cast(str, self._panel_sync._run(self._area.get_state()))

    def __repr__(self) -> str:
        """String representation."""
        return f"<AreaSync {self._area.number}: {self._area.name} ({self._area.state})>"
