"""``?Zi`` output programming rows (docs/protocol.md "Programming pages ``?Z…``").

One 14-character fixed part on every firmware level: :data:`OUTPUT_LAYOUTS`.
"""

from typing import Final

from ...layouts import LayoutTable, fixed_layout

OUTPUT_LAYOUTS: Final = LayoutTable(
    name="outputs",
    entries=(
        (
            range(1, 600),
            fixed_layout(
                "outputs_v1",
                ("number", 3),
                ("serial_num", 8),
                ("out_supv", 1),
                ("rt_stat", 1),
                ("tripwbell", 1),
            ),
        ),
    ),
    build=dict[str, str],
)
"""``?Zi`` row layout (levels 600 and above use it too)."""
