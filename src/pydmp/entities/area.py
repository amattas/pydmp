"""Area handle."""

import logging
from typing import TYPE_CHECKING

from ..exceptions import DMPInvalidParameterError
from ..model.state import AreaState, parse_state
from ..wire.fields import AREA_MAX

if TYPE_CHECKING:
    from ..model.snapshot import AreaInfo
    from .sender import CommandSender

_LOGGER = logging.getLogger(__name__)


class Area:
    """A live DMP area: number, name, armed state and the ``?WA`` flags, plus its commands.

    ``state`` is ``None`` until the panel was read (``DMPPanel.refresh()``); an arm or disarm command does
    not change it, the next read does.
    """

    def __init__(
        self, panel: "CommandSender", number: int, name: str = "", state: AreaState | str | None = None
    ) -> None:
        """Initialize area.

        Args:
            panel: Parent panel instance
            number: Area number (1-32)
            name: Area name
            state: Current area state, a member or its wire letter (``None``: not read yet)

        Raises:
            DMPInvalidParameterError: If the number is outside 1-32 or the state letter is unknown.
        """
        if not 1 <= number <= AREA_MAX:
            raise DMPInvalidParameterError(f"Area number must be between 1 and {AREA_MAX}")

        self.panel = panel
        self.number = number
        self.name = name
        self._state = None if state is None else parse_state(AreaState, state)
        self._in_alarm = self._in_schedule = self._late = False

        _LOGGER.debug("Area %s initialized: %s", number, name)

    @property
    def state(self) -> AreaState | None:
        """Armed or disarmed; ``None`` until the panel was read."""
        return self._state

    @property
    def in_alarm(self) -> bool:
        """The ``?WA`` alarm status flag."""
        return self._in_alarm

    @property
    def in_schedule(self) -> bool:
        """The ``?WA`` schedule status flag."""
        return self._in_schedule

    @property
    def late(self) -> bool:
        """The ``?WA`` late status flag."""
        return self._late

    def update_state(self, state: AreaState | str, name: str | None = None) -> None:
        """Update area state from status response.

        Args:
            state: New state, a member or its wire letter (``A`` armed, ``D`` disarmed)
            name: Updated name (optional)

        Raises:
            DMPInvalidParameterError: If the state letter is unknown.
        """
        old_state, self._state = self._state, parse_state(AreaState, state)
        if name:
            self.name = name
        if old_state is not None and old_state != self._state:  # the first read is not a change
            _LOGGER.info("Area %s state changed: %s → %s", self.number, old_state, self._state)

    def update_from(self, info: "AreaInfo") -> None:
        """Take the state, name and flags of one ``?WA`` row.

        Args:
            info: The area as the panel reported it.
        """
        self.update_state(info.state, info.name)
        self._in_alarm, self._in_schedule, self._late = info.in_alarm, info.in_schedule, info.late

    @property
    def is_armed(self) -> bool:
        """Check if area is armed."""
        return self._state is AreaState.ARMED

    @property
    def is_disarmed(self) -> bool:
        """Check if area is disarmed."""
        return self._state is AreaState.DISARMED

    async def arm(
        self,
        bypass_faulted: bool = False,  # noqa: FBT001, FBT002 - 1.x positional call shape
        force_arm: bool = False,  # noqa: FBT001, FBT002 - 1.x positional call shape
        instant: bool | None = None,  # noqa: FBT001 - 1.x positional call shape
    ) -> None:
        """Arm area (``state`` changes on the next read, not here).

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
        _LOGGER.info("Area %s arm command sent", self.number)

    async def disarm(self) -> None:
        """Disarm area (``state`` changes on the next read, not here).

        Note: User code validation is typically done at the application level,
        not sent to the panel in the protocol.

        Raises:
            DMPAreaError: If the panel refuses the command.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
        """
        _LOGGER.info("Disarming area %s", self.number)
        await self.panel.disarm_areas([self.number])
        _LOGGER.info("Area %s disarm command sent", self.number)

    async def get_state(self) -> AreaState | None:
        """Read areas and zones (``?WA`` + ``?WB``, the 1.x scope; no ``?WQ``) and return this area's state.

        Returns:
            Current area state

        Raises:
            DMPConnectionError: If not connected, or the connection fails.
            DMPCommandError: If the panel refuses a page.
            DMPInvalidResponseError: If a reply cannot be decoded or a scan does not end within its bound.
        """
        await self.panel._read(outputs=False)  # noqa: SLF001 - the panel's area and zone read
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
            "in_alarm": self.in_alarm,
            "in_schedule": self.in_schedule,
            "late": self.late,
            "is_armed": self.is_armed,
            "is_disarmed": self.is_disarmed,
        }
