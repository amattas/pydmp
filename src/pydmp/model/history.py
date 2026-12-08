"""The event-history window (docs/protocol.md "Get time / event history ``?EM`` ``?EI``").

Frozen values; the window is opened by ``?EM<m><UUUUU><LLLLL>`` and read by
:meth:`pydmp.DMPPanel.get_event_history`.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import final

from ..exceptions import DMPInvalidParameterError

__all__ = ["HistoryBuffer", "HistoryWindow"]


class HistoryBuffer(StrEnum):
    """The panel event buffer a window reads: the ``m`` letter of ``?EM<m>``."""

    STANDARD = "S"
    DOOR_ACCESS = "D"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class HistoryWindow:
    """A window of past events, bounded in minutes ago.

    Attributes:
        older_minutes: The older bound, minutes ago (``UUUUU``, 0-65535).
        newer_minutes: The newer bound, minutes ago (``LLLLL``, 0-65535); 0 is now.
        buffer: The standard or the door-access buffer.

    Raises:
        DMPInvalidParameterError: If ``newer_minutes`` is greater than ``older_minutes`` (the 0-65535 range is
            checked when the request is built, before anything is sent).
    """

    older_minutes: int
    newer_minutes: int = 0
    buffer: HistoryBuffer = HistoryBuffer.STANDARD

    def __post_init__(self) -> None:
        """Reject an inverted window (the newer bound older than the older one)."""
        if self.newer_minutes > self.older_minutes:
            raise DMPInvalidParameterError("history window: the newer bound must not exceed the older bound")
