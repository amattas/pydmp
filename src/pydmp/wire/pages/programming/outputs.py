"""``?Zi`` output programming rows (docs/protocol.md "Programming pages ``?Z…``").

One 14-character fixed part on every firmware level: :data:`OUTPUT_LAYOUTS`.
"""

from collections.abc import Mapping
from typing import Final

from ....model.programming import OutputProgramming
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, fixed_layout
from ...replies import Data
from ..scans import ScanPage
from ._rows import bounded, convert, decode_page, raw

_OUTPUT_NUMBER: Final = bounded(999)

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


def _output(fields: Mapping[str, str]) -> OutputProgramming:
    return OutputProgramming(
        number=convert(fields, "Zi", "number", _OUTPUT_NUMBER),
        name=fields["name"],
        serial=fields["serial_num"],
        fields=raw(fields),
    )


def decode_output_page(payload: str, *, level: FirmwareLevel) -> ScanPage[OutputProgramming]:
    """Decode one ``*Zi`` reply: rows from the requested output, then a ``-`` fill.

    The page has no end signal (the walk stops when a re-sent page brings no new output, docs/protocol.md
    "``?Zi<NNN>`` outputs", inferred), so ``end`` is always false.

    Args:
        payload: The ``*Zi`` reply after its root.
        level: The panel's firmware level, which selects the layout.

    Returns:
        The page; a malformed row (short, non-digit number or 000) is counted in ``skipped``.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the page does not end in a ``-`` fill, or it has rows and none starts with
            a number.
    """
    page = decode_page(Data("Zi", payload), "Zi", level=level, layouts=OUTPUT_LAYOUTS, build=_output)
    return ScanPage(page.records, end=False, skipped=page.skipped)
