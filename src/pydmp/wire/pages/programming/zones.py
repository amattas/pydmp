"""``?ZL``/``?Zl`` zone programming rows (docs/protocol.md "Programming pages ``?Z…``")."""

from typing import Final

from ...layouts import LayoutTable

ZONE_LAYOUTS: Final = LayoutTable(name="zones", entries=(), build=dict[str, str])
"""``?ZL``/``?Zl`` row layouts by firmware level."""
