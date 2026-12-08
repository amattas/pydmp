"""Synchronous facades: each runs the async API on its own private event loop thread."""

from .events import DMPStatusServerSync
from .panel import DMPPanelSync, discover_sync
from .session import DMPTransportSync

__all__ = ["DMPPanelSync", "DMPStatusServerSync", "DMPTransportSync", "discover_sync"]
