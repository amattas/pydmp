"""What a handle needs from its panel."""

from typing import Protocol

from ..wire.replies import Reply
from ..wire.spec import Request


class CommandSender(Protocol):
    """The panel side of an entity handle."""

    async def update_status(self) -> None:
        """Refresh area and zone state from the panel."""

    async def _send(self, request: Request) -> Reply:
        """Send one request and return its reply."""
        ...
