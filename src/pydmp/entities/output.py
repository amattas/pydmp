"""Output handle."""

import logging
from typing import TYPE_CHECKING, Final

from ..const.events import DMPRealTimeStatusEvent
from ..exceptions import DMPInvalidParameterError, DMPOutputError
from ..wire import registry
from ..wire.replies import Nak

if TYPE_CHECKING:
    from .sender import CommandSender

_LOGGER = logging.getLogger(__name__)
_OUTPUT_MAX: Final = 999
# The local state an accepted !Q mode leaves (Outputs !Q).
_MODE_STATE: Final = {
    "O": DMPRealTimeStatusEvent.OUTPUT_OFF.value,
    "P": DMPRealTimeStatusEvent.OUTPUT_PULSE.value,
    "S": DMPRealTimeStatusEvent.OUTPUT_ON.value,
    "M": DMPRealTimeStatusEvent.OUTPUT_MOMENTARY.value,
}


class Output:
    """Represents a DMP output."""

    def __init__(self, panel: "CommandSender", number: int, name: str = "", state: str = "unknown") -> None:
        """Initialize output.

        Args:
            panel: Parent panel instance
            number: Output number (1-999)
            name: Output name
            state: Current output state

        Raises:
            DMPInvalidParameterError: If the number is outside 1-999.
        """
        if not 1 <= number <= _OUTPUT_MAX:
            raise DMPInvalidParameterError("Output number must be between 1 and 999")

        self.panel = panel
        self.number = number
        self.name = name
        self._state = state

        _LOGGER.debug("Output %s initialized: %s", number, name)

    @property
    def state(self) -> str:
        """Get current state."""
        return self._state

    def update_state(self, state: str, name: str | None = None) -> None:
        """Update output state.

        Args:
            state: New state
            name: Updated name (optional)
        """
        old_state = self._state
        self._state = state
        if name:
            self.name = name

        if old_state != state:
            _LOGGER.info("Output %s state changed: %s → %s", self.number, old_state, state)

    @property
    def is_on(self) -> bool:
        """Check if output is on."""
        return self._state == DMPRealTimeStatusEvent.OUTPUT_ON.value

    @property
    def is_off(self) -> bool:
        """Check if output is off."""
        return self._state == DMPRealTimeStatusEvent.OUTPUT_OFF.value

    @property
    def formatted_number(self) -> str:
        """Get zero-padded 3-digit output number."""
        return f"{self.number:03d}"

    async def set_mode(self, mode: str) -> None:
        """Set output mode.

        Args:
            mode: Output mode ('O'=Off, 'P'=Pulse, 'S'=Steady, 'M'=Momentary, 'T'=Temporal)

        Raises:
            DMPInvalidParameterError: If the mode is not one of those letters (nothing is sent).
            DMPOutputError: If the panel refuses the command.
        """
        _LOGGER.info("Setting output %s to mode %s", self.number, mode)
        reply = await self.panel._send(registry.SET_OUTPUT.build(output=self.number, mode=mode))
        if isinstance(reply, Nak):
            raise DMPOutputError(registry.SET_OUTPUT.name, reply)
        if mode in _MODE_STATE:
            self._state = _MODE_STATE[mode]
        _LOGGER.info("Output %s set to mode %s", self.number, mode)

    async def turn_on(self) -> None:
        """Turn output on (steady mode).

        Raises:
            DMPOutputError: If the panel refuses the command.
        """
        await self.set_mode("S")

    async def turn_off(self) -> None:
        """Turn output off.

        Raises:
            DMPOutputError: If the panel refuses the command.
        """
        await self.set_mode("O")

    async def pulse(self) -> None:
        """Pulse output (momentary activation).

        Raises:
            DMPOutputError: If the panel refuses the command.
        """
        await self.set_mode("P")

    async def toggle(self) -> None:
        """Toggle output state.

        Raises:
            DMPOutputError: If the panel refuses the command.
        """
        # Toggle between steady and off
        if self._state == DMPRealTimeStatusEvent.OUTPUT_ON.value:
            await self.turn_off()
        else:
            await self.turn_on()

    def __repr__(self) -> str:
        """String representation."""
        return f"<Output {self.number}: {self.name} ({self._state})>"

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable representation of the output."""
        return {
            "number": self.number,
            "name": self.name,
            "state": self.state,
            "is_on": self.is_on,
            "is_off": self.is_off,
        }
