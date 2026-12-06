"""Panel discovery over SDDP (docs/protocol.md "Discovery (SDDP)"): ``discover()`` and ``SddpListener``."""

from .listener import SddpListener
from .scanner import discover
from .sddp import SDDP_GROUP, SDDP_PORT, ChangeKind, DiscoveredPanel, DiscoveryChange

__all__ = ["SDDP_GROUP", "SDDP_PORT", "ChangeKind", "DiscoveredPanel", "DiscoveryChange", "SddpListener", "discover"]
