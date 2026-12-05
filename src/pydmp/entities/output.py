"""Output handle."""

import logging
from typing import TYPE_CHECKING, Final

from ..exceptions import DMPInvalidParameterError
from ..model.state import OUTPUT_ACTIVE_STATES, OutputState, parse_state
from ..wire.fields import OutputSelector

if TYPE_CHECKING:
    from ..model.snapshot import OutputInfo
    from .sender import CommandSender

_LOGGER = logging.getLogger(__name__)
SELECTOR: Final = OutputSelector(favorites=True)
"""Selector rules of an output handle: the ``!Q`` selectors (3 digits, ``Dnn``, ``Fnn`` 01-20)."""
# Outputs ?WQ<sss>: an output set momentary reads back O; every other mode reads back as itself.
_READ_BACK: Final = {OutputState.MOMENTARY: OutputState.OFF}


class Output:
    """A live DMP output: selector, name and ``?WQ`` letter, plus its ``!Q`` commands.

    ``state`` is ``None`` until the panel was read (``DMPPanel.get_outputs()`` or ``refresh()``); after an
    accepted command it is the letter the panel reads back.
    """

    def __init__(
        self, panel: "CommandSender", selector: int | str, name: str = "", state: OutputState | str | None = None
    ) -> None:
        """Initialize output.

        Args:
            panel: Parent panel instance
            selector: Output number 1-999, or a selector string (``"001"``, door ``"D01"``, favorite ``"F05"``)
            name: Output name
            state: Current state, a member or its ``?WQ`` letter (``None``: not read yet)

        Raises:
            DMPInvalidParameterError: If the selector or the state letter is invalid.
        """
        self.panel = panel
        self._selector = SELECTOR.normalise(selector)
        self.number = int(self._selector) if self._selector.isdigit() else None
        self.name = name
        self._state = None if state is None else parse_state(OutputState, state)

        _LOGGER.debug("Output %s initialized: %s", self._selector, name)

    @property
    def selector(self) -> str:
        """The canonical selector: 3 digits (``"001"``), a door (``"D01"``) or a favorite (``"F05"``)."""
        return self._selector

    @property
    def state(self) -> OutputState | None:
        """The ``?WQ`` letter; ``None`` until the panel was read."""
        return self._state

    def update_state(self, state: OutputState | str, name: str | None = None) -> None:
        """Update the output state.

        Args:
            state: New state, a member or its ``?WQ`` letter
            name: Updated name (optional)

        Raises:
            DMPInvalidParameterError: If the state letter is unknown.
        """
        old_state, self._state = self._state, parse_state(OutputState, state)
        if name:
            self.name = name
        if old_state != self._state:
            _LOGGER.debug("Output %s state changed: %s → %s", self._selector, old_state, self._state)

    def update_from(self, info: "OutputInfo") -> None:
        """Take the state and name of one ``?WQ`` row (an unnamed output's name is empty).

        Args:
            info: The output as the panel reported it.
        """
        self.update_state(info.state)
        self.name = info.name

    @property
    def is_on(self) -> bool:
        """Whether the output is active: steady, pulse, temporal or wink."""
        return self._state in OUTPUT_ACTIVE_STATES

    @property
    def is_off(self) -> bool:
        """Whether the output reads back off."""
        return self._state is OutputState.OFF

    async def set_mode(self, mode: OutputState) -> None:
        """Send ``!Q<selector><mode>``; once accepted, the state is the read-back letter.

        Args:
            mode: ``OFF``, ``STEADY``, ``PULSE``, ``MOMENTARY`` (reads back ``OFF``) or ``TEMPORAL``.

        Raises:
            DMPInvalidParameterError: If the mode is not one of those (nothing is sent).
            DMPOutputError: If the panel refuses the command (``-Q``).
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
        """
        await self.panel.set_output(self._selector, mode)
        self.update_state(_READ_BACK.get(mode, mode))

    async def turn_on(self) -> None:
        """Turn the output on (steady).

        Raises:
            DMPOutputError: If the panel refuses the command.
        """
        await self.set_mode(OutputState.STEADY)

    async def turn_off(self) -> None:
        """Turn the output off.

        Raises:
            DMPOutputError: If the panel refuses the command.
        """
        await self.set_mode(OutputState.OFF)

    async def pulse(self) -> None:
        """Pulse the output.

        Raises:
            DMPOutputError: If the panel refuses the command.
        """
        await self.set_mode(OutputState.PULSE)

    async def temporal(self) -> None:
        """Set the output temporal.

        Raises:
            DMPOutputError: If the panel refuses the command.
        """
        await self.set_mode(OutputState.TEMPORAL)

    async def toggle(self) -> None:
        """Turn an off output on (steady) and an active one off; the state is not re-read first.

        Raises:
            DMPInvalidParameterError: If the state is ``None`` (never read) or a panic state (nothing is sent).
            DMPOutputError: If the panel refuses the command.
        """
        if self._state is OutputState.OFF:
            await self.turn_on()
        elif self._state in OUTPUT_ACTIVE_STATES:
            await self.turn_off()
        else:
            raise DMPInvalidParameterError(f"Output {self._selector}: toggle needs a known on/off state")

    def __repr__(self) -> str:
        """String representation."""
        return f"<Output {self._selector}: {self.name} ({self._state})>"

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable representation of the output."""
        return {
            "selector": self._selector,
            "number": self.number,
            "name": self.name,
            "state": None if self._state is None else self._state.value,
            "is_on": self.is_on,
            "is_off": self.is_off,
        }
