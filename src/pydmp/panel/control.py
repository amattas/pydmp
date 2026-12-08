"""Control commands: arm, disarm, zone bypass/restore, outputs, alarm silence and sensor reset."""

from ..entities.output import SELECTOR
from ..exceptions import DMPAreaError, DMPOutputError, DMPZoneError
from ..model.results import ArmResult
from ..model.state import OutputState, read_back
from ..wire import registry
from ..wire.codes import AckCode
from .core import _PanelCore


class ControlMixin(_PanelCore):
    """Arming, zones, outputs, alarm silence and sensor reset ("Control commands"); each refusal raises one error."""

    async def arm_areas(
        self,
        area_numbers: list[int] | tuple[int, ...],
        bypass_faulted: bool = False,  # noqa: FBT001, FBT002 - 1.x positional call shape
        force_arm: bool = False,  # noqa: FBT001, FBT002 - 1.x positional call shape
        instant: bool | None = None,  # noqa: FBT001 - 1.x positional call shape
    ) -> ArmResult:
        """Arm one or more areas in a single command: ``!C<AA>[<AA>…],<B><F><I>``.

        All three flags are always sent; ``instant=None`` sends ``N``. What the instant flag does depends
        on the panel's Instant Arm option (**[bench]**, docs/protocol.md open item 3).

        Args:
            area_numbers: Areas 1-32, each once.
            bypass_faulted: Bypass faulted zones (``B`` = ``Y``).
            force_arm: Force arm bad zones (``F`` = ``Y``).
            instant: Remove entry/exit delays (``I`` = ``Y``); what the panel does with it depends on its
                Instant Arm option (**[bench]**, docs/protocol.md open item 3).

        Returns:
            The areas and whether the panel bypassed (``+CB``) or forced (``+CF``) zones.

        Raises:
            DMPArmRefusedError: If faulted zones stopped the arm (``-CS``: nothing was armed; ``-CL``: unconfirmed).
            DMPAreaError: If the panel refuses the command (``-CA``: no valid area).
            DMPCommandRejectedError: If the panel answers ``--`` (a status gate whose meaning is not
                established, **[bench]**, docs/protocol.md open item 3).
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidParameterError: If the areas are empty, repeat, or are not ``int`` areas 1-32, or a
                flag is not a ``bool`` (``instant`` may also be ``None``); raised before anything is sent.
        """
        session = self._require_session()
        instant_flag = False if instant is None else instant
        request = registry.ARM.build(
            areas=area_numbers,
            bypass=bypass_faulted,
            force=force_arm,
            instant=instant_flag,
        )
        ack = await session.expect_ack(request, error=DMPAreaError)
        return ArmResult(
            areas=tuple(area_numbers),
            bypassed=ack.code is AckCode.CB,
            forced=ack.code is AckCode.CF,
        )

    async def disarm_areas(self, area_numbers: list[int] | tuple[int, ...]) -> None:
        """Disarm one or more areas in a single command: ``!O<AA>[<AA>…]``.

        Args:
            area_numbers: Areas 1-32, each once.

        Raises:
            DMPAreaError: If the panel refuses the command (``-OA`` no valid area, ``-OO`` Remote Disarm off).
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidParameterError: If the areas are empty, repeat, or are not ``int`` areas 1-32
                (raised before anything is sent).
        """
        await self._require_session().expect_ack(registry.DISARM.build(areas=area_numbers), error=DMPAreaError)

    async def bypass_zone(self, zone: int) -> None:
        """Bypass a zone: ``!X<ZZZ>``.

        Args:
            zone: Zone number, 1-999.

        Raises:
            DMPZoneError: If the panel refuses (``-XU`` unused zone, ``-XP`` priority zone).
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidParameterError: If the zone is not 1-999 (nothing is sent).
        """
        await self._require_session().expect_ack(registry.BYPASS_ZONE.build(zone=zone), error=DMPZoneError)

    async def restore_zone(self, zone: int) -> None:
        """Restore (un-bypass) a zone: ``!Y<ZZZ>``.

        Args:
            zone: Zone number, 1-999.

        Raises:
            DMPZoneError: If the panel refuses (``-YU`` unused zone).
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidParameterError: If the zone is not 1-999 (nothing is sent).
        """
        await self._require_session().expect_ack(registry.RESTORE_ZONE.build(zone=zone), error=DMPZoneError)

    async def set_output(self, selector: int | str, mode: OutputState) -> None:
        """Set an output: ``!Q<SSS><M>``; once accepted, its live handle (if any) takes the read-back letter.

        Args:
            selector: Output number 1-999, or a selector string ``"001"``-``"999"``, ``"D01"``-``"D96"`` (door;
                ``!QDnn`` is docs/protocol.md open item 6 **[bench]**)
                or ``"F01"``-``"F20"`` (favorite). ``000`` is the alarm silence: :meth:`silence_alarm`.
            mode: ``OFF``, ``STEADY``, ``PULSE``, ``MOMENTARY`` or ``TEMPORAL`` (the panel never rejects a
                mode, so it is validated here).

        Raises:
            DMPOutputError: If the panel refuses (``-Q`` invalid selector).
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
            DMPInvalidParameterError: If the selector or the mode is invalid (nothing is sent).
        """
        request = registry.SET_OUTPUT.build(output=selector, mode=mode)
        await self._require_session().expect_ack(request, error=DMPOutputError)
        if (handle := self._registry.outputs.get(SELECTOR.normalise(selector))) is not None:
            handle.update_state(read_back(mode))

    async def silence_alarm(self) -> None:
        """Silence the alarm: ``!Q000O`` (Outputs ``!Q``; unconfirmed on a panel, open item 6 **[bench]**).

        Raises:
            DMPCommandNAKError: If the panel refuses (``-Q``: unable to silence alarm).
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
        """
        await self._require_session().expect_ack(registry.SILENCE_ALARM.build())

    async def sensor_reset(self) -> None:
        """Send sensor reset command to the panel (``!E001``).

        Raises:
            DMPCommandNAKError: If the panel refuses the command.
            DMPCommandRejectedError: If the panel answers ``--``.
            DMPConnectionError: If not connected, or the connection fails.
        """
        await self._require_session().expect_ack(registry.SENSOR_RESET.build(selector="001"))
