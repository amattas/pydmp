"""SDDP discovery constants (docs/protocol.md "Discovery (SDDP)"), shared by the library and the CLI."""

from typing import Final

SDDP_GROUP: Final = "239.255.255.250"
"""The SDDP multicast group."""
SDDP_PORT: Final = 1902
"""The SDDP UDP port."""
ALL_INTERFACES: Final = "0.0.0.0"  # noqa: S104 - discovery must reach every interface by default  # nosec B104
"""The default ``bind`` of a search or listener: every local interface."""
