"""Synchronous facades: each runs the async API on its own private event loop thread."""

from .panel import DMPPanelSync

__all__ = ["DMPPanelSync"]
