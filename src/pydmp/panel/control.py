"""Control commands: arm, disarm and sensor reset (docs/protocol.md "Control commands")."""

from ..exceptions import DMPConnectionError
from ..wire import registry
from ..wire.replies import Nak
from .core import _PanelCore


class ControlMixin(_PanelCore):
    """Arming and sensor reset."""

    async def arm_areas(
        self,
        area_numbers: list[int] | tuple[int, ...],
        bypass_faulted: bool = False,  # noqa: FBT001, FBT002 - 1.x positional call shape
        force_arm: bool = False,  # noqa: FBT001, FBT002 - 1.x positional call shape
        instant: bool | None = None,  # noqa: FBT001 - 1.x positional call shape
    ) -> None:
        """Arm one or more areas in a single command: ``!C<AA>[<AA>…],<B><F><I>``.

        All three flags are always sent; ``instant=None`` sends ``N``.

        Raises:
            DMPConnectionError: If not connected, or the panel rejects the command.
            DMPInvalidParameterError: If the areas are empty, repeat, or are not ``int`` areas 1-32
                (raised before anything is sent).
        """
        self._require_session()
        request = registry.ARM.build(
            areas=area_numbers,
            bypass=bypass_faulted,
            force=force_arm,
            instant=bool(instant),
        )
        if isinstance(await self._send(request), Nak):
            raise DMPConnectionError("Panel rejected arm command")

    async def disarm_areas(self, area_numbers: list[int] | tuple[int, ...]) -> None:
        """Disarm one or more areas in a single command: ``!O<AA>[<AA>…]``.

        Raises:
            DMPConnectionError: If not connected, or the panel rejects the command.
            DMPInvalidParameterError: If the areas are empty, repeat, or are not ``int`` areas 1-32
                (raised before anything is sent).
        """
        self._require_session()
        if isinstance(await self._send(registry.DISARM.build(areas=area_numbers)), Nak):
            raise DMPConnectionError("Panel rejected disarm command")

    async def sensor_reset(self) -> None:
        """Send sensor reset command to the panel (``!E001``).

        Raises:
            DMPConnectionError: If not connected or the request fails.
        """
        self._require_session()
        await self._send(registry.SENSOR_RESET.build(selector="001"))
