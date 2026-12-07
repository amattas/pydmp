"""``DMPPanel``: the async panel controller, assembled from its mixins."""

from .._compat import deprecated
from .actions import ActionsMixin
from .control import ControlMixin
from .events import EventsMixin
from .hazardous import HazardousMixin
from .history import HistoryMixin
from .programming import ProgrammingMixin
from .status import StatusMixin, update_status_body
from .system import SystemMixin
from .users import UsersMixin


class DMPPanel(
    StatusMixin,
    SystemMixin,
    ControlMixin,
    UsersMixin,
    ActionsMixin,
    HazardousMixin,
    ProgrammingMixin,
    HistoryMixin,
    EventsMixin,
):
    """High-level async interface to a DMP panel."""

    # Defined here, not in StatusMixin, so the warning names DMPPanel.update_status().
    @deprecated(
        "DMPPanel.refresh() (also reads outputs, and a ?WQ failure fails it); the 1.x scope is Area.get_state()"
    )
    async def update_status(self) -> None:
        """Update every area and zone from the panel (``?WA`` + ``?WB``, the 1.x scope; no ``?WQ``).

        Returns ``None``; :meth:`refresh` also reads outputs.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses a page (``--`` or a ``-`` token).
            DMPInvalidResponseError: If a reply cannot be decoded or answers another command.
        """
        await update_status_body(self)


__all__ = ["DMPPanel"]
