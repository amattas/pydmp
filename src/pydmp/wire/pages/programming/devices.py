"""``?ZF`` device programming rows (docs/protocol.md "Programming pages ``?Z…``")."""

from typing import Final

from ...layouts import LayoutTable

DEVICE_LAYOUTS: Final = LayoutTable(name="devices", entries=(), build=dict[str, str])
"""``?ZF`` row layouts by firmware level."""
