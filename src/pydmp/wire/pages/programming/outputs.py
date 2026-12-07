"""``?Zi`` output programming rows (docs/protocol.md "Programming pages ``?Z…``").

One 14-character fixed part on every firmware level: :data:`OUTPUT_LAYOUTS`.
"""

from collections.abc import Mapping
from typing import Final

from ....model.programming import OutputProgramming
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, NumberedPage, fixed_layout
from ...replies import Data
from ._rows import bounded, convert, decode_page, raw

_OUTPUT_NUMBER: Final = bounded(999)
_NUMBER_WIDTH: Final = 3
_RECORD_END: Final = "\x1e"

OUTPUT_LAYOUTS: Final = LayoutTable(
    name="outputs",
    entries=(
        (
            range(1, 600),
            fixed_layout(
                "outputs_v1",
                ("number", _NUMBER_WIDTH),
                ("serial_num", 8),
                ("out_supv", 1),
                ("rt_stat", 1),
                ("tripwbell", 1),
            ),
        ),
    ),
    build=dict[str, str],
    fallback=False,
)
"""``?Zi`` row layout (the 6xx line, levels 600 and up, has its own layouts and is refused)."""


def _output(fields: Mapping[str, str]) -> OutputProgramming:
    return OutputProgramming(
        number=convert(fields, "Zi", "number", _OUTPUT_NUMBER),
        name=fields["name"],
        serial=fields["serial_num"],
        fields=raw(fields),
    )


def decode_output_page(
    data: Data, *, level: FirmwareLevel, repeat: int | None = None
) -> NumberedPage[OutputProgramming]:
    """Decode one ``*Zi`` reply: rows from the requested output, then a ``-`` fill.

    The walk re-sends ``?Zi<last number>``; that row comes back first and is dropped here, so it is neither
    returned nor counted twice (docs/protocol.md "``?Zi<NNN>`` outputs", inferred; **[bench]**, open item 7).

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout.
        repeat: The re-sent output number; a first row carrying it is dropped.

    Returns:
        The page; ``last_number`` is the final row's number, ``None`` when the page has no row or its final row
        has no 3-digit number (a ``Dnn``/``Fnn`` key, open item 7 **[bench]**: the walk cannot step past it). A
        malformed row (short, non-digit number or 000) is counted in ``skipped``.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not a ``*Zi`` page ending in a ``-`` fill.
    """
    if repeat is not None:
        head, end, rest = data.payload.partition(_RECORD_END)
        if end and head[:_NUMBER_WIDTH] == f"{repeat:03d}":
            data = Data(data.root, rest)
    return decode_page(data, "Zi", level=level, layouts=OUTPUT_LAYOUTS, build=_output, final_row=True)
