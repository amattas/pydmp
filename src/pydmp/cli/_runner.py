"""Panel construction shared by the PyDMP CLI panel commands."""

from typing import Any

from ..const.protocol import DEFAULT_PORT
from ..panel import DMPPanel


def _make_panel(panel_config: dict[str, Any]) -> DMPPanel:
    """Construct a DMPPanel using the configured port/timeout (falling back to defaults)."""
    return DMPPanel(
        port=int(panel_config.get("port", DEFAULT_PORT)),
        timeout=float(panel_config.get("timeout", 10.0)),
    )
