"""What a handle needs from its panel."""

from typing import TYPE_CHECKING, Protocol

from ..model.results import ArmResult
from ..model.state import OutputState

if TYPE_CHECKING:
    from ..model.snapshot import PanelSnapshot


class CommandSender(Protocol):
    """The panel commands an entity handle delegates to (``DMPPanel`` implements them)."""

    async def arm_areas(
        self,
        area_numbers: list[int] | tuple[int, ...],
        bypass_faulted: bool = False,  # noqa: FBT001, FBT002 - DMPPanel's 1.x call shape
        force_arm: bool = False,  # noqa: FBT001, FBT002 - DMPPanel's 1.x call shape
        instant: bool | None = None,  # noqa: FBT001 - DMPPanel's 1.x call shape
    ) -> ArmResult:
        """Arm areas (``!C``)."""
        ...

    async def disarm_areas(self, area_numbers: list[int] | tuple[int, ...]) -> None:
        """Disarm areas (``!O``)."""

    async def bypass_zone(self, zone: int) -> None:
        """Bypass a zone (``!X``)."""

    async def restore_zone(self, zone: int) -> None:
        """Restore a zone (``!Y``)."""

    async def set_output(self, selector: int | str, mode: OutputState) -> None:
        """Set an output (``!Q``)."""

    async def _read(self, *, full: bool) -> "PanelSnapshot":
        """Read area and zone state from the panel, and output and system state when ``full`` is set."""
        ...
