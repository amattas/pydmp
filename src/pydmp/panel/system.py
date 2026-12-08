"""System status (``?WS``) and inventory (``?WX``) of the panel (docs/protocol.md "Status queries")."""

from ..model.snapshot import Inventory, SystemStatus
from ..session.session import Session
from ..wire import registry
from ..wire.pages.system import decode_inventory, decode_system_status
from ..wire.spec import CursorGroup
from .core import _PanelCore


async def read_system_status(session: Session) -> SystemStatus:
    """Send ``?WS`` and decode its reply (one round trip; no cursor).

    Args:
        session: The logged-in session.

    Returns:
        The system items.

    Raises:
        DMPConnectionError: If the connection fails.
        DMPCommandError: If the panel refuses the query.
        DMPInvalidResponseError: If the reply is malformed or answers another command.
    """
    return decode_system_status(await session.expect_data(registry.SYSTEM_STATUS.build()))


class SystemMixin(_PanelCore):
    """``get_system_status()`` and ``get_inventory()``; ``refresh()`` also reads the system status."""

    async def get_system_status(self) -> SystemStatus:
        """Read the system items (``?WS``): telephone lines, AC power, battery, tamper, printer, wireless.

        Returns:
            The items; ``None`` for an item the panel does not use.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses the query.
            DMPInvalidResponseError: If the reply is malformed or answers another command.
        """
        return await read_system_status(self._require_session())

    async def get_inventory(self) -> Inventory:
        """Read the counts of programmed areas, zones and users (``?WX``).

        Slow (the panel scans every user slot), so it waits up to the command's 60 s timeout, and it holds the
        status cursor it shares with the ``?WA``/``?WB`` scans: a concurrent ``refresh()`` waits for it. Read it on
        demand, not on every poll.

        Returns:
            The counts.

        Raises:
            DMPConnectionError: If not connected or the connection fails.
            DMPCommandError: If the panel refuses the query.
            DMPInvalidResponseError: If the reply is malformed or answers another command.
        """
        session = self._require_session()
        async with session.cursor(CursorGroup.STATUS):
            data = await session.expect_data(registry.INVENTORY.build())
        return decode_inventory(data)
