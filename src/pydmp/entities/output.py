"""Output handle."""

import logging
from typing import TYPE_CHECKING, Final

from ..const.events import DMPRealTimeStatusEvent
from ..wire.fields import OutputSelector

if TYPE_CHECKING:
    from ..model.snapshot import OutputInfo
    from .sender import CommandSender

_LOGGER = logging.getLogger(__name__)
SELECTOR: Final = OutputSelector(favorites=True)
"""Selector rules of an output handle: the ``!Q`` selectors (3 digits, ``Dnn``, ``Fnn`` 01-20)."""
# The local state an accepted !Q mode leaves (Outputs !Q).
_MODE_STATE: Final = {
    "O": DMPRealTimeStatusEvent.OUTPUT_OFF.value,
    "P": DMPRealTimeStatusEvent.OUTPUT_PULSE.value,
    "S": DMPRealTimeStatusEvent.OUTPUT_ON.value,
    "M": DMPRealTimeStatusEvent.OUTPUT_MOMENTARY.value,
}


class Output:
    """Represents a DMP output."""

    def __init__(self, panel: "CommandSender", selector: int | str, name: str = "", state: str = "unknown") -> None:
        """Initialize output.

        Args:
            panel: Parent panel instance
            selector: Output number 1-999, or a selector string (``"001"``, door ``"D01"``, favorite ``"F05"``)
            name: Output name
            state: Current output state

        Raises:
            DMPInvalidParameterError: If the selector is invalid.
        """
        self.panel = panel
        self._selector = SELECTOR.normalise(selector)
        self.number = int(self._selector) if self._selector.isdigit() else None
        self.name = name
        self._state = state

        _LOGGER.debug("Output %s initialized: %s", self._selector, name)

    @property
    def selector(self) -> str:
        """The canonical selector: 3 digits (``"001"``), a door (``"D01"``) or a favorite (``"F05"``)."""
        return self._selector

    @property
    def state(self) -> str:
        """Get current state."""
        return self._state

    def update_from(self, info: "OutputInfo") -> None:
        """Take the state and name of one ``?WQ`` row (an unnamed output's name is empty).

        Args:
            info: The output as the panel reported it.
        """
        self.update_state(info.state)
        self.name = info.name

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
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
        """
        _LOGGER.info("Setting output %s to mode %s", self.number, mode)
        await self.panel.set_output(self._selector, mode)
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
