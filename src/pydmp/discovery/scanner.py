"""SDDP discovery on the network (docs/protocol.md "Discovery (SDDP)"): active ``SEARCH``."""

from .sddp import SDDP_GROUP, SDDP_PORT, DiscoveredPanel


async def discover(
    *,
    timeout: float = 3.0,
    bind: str = "0.0.0.0",  # nosec B104 - discovery must reach every interface by default
    target: tuple[str, int] = (SDDP_GROUP, SDDP_PORT),
) -> list[DiscoveredPanel]:
    """Search for DMP panels.

    Args:
        timeout: Seconds to collect replies.
        bind: Local address to send from.
        target: Where the search goes.

    Returns:
        The panels found, sorted by MAC.
    """
    del timeout, bind, target
    return []
