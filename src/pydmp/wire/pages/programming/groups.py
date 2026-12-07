"""``?ZG`` output group rows (docs/protocol.md "Programming pages ``?Z…``", ``?ZG<NNN>`` output groups).

One 27-character fixed part on every firmware level, then the name: :data:`OUTPUT_GROUP_LAYOUTS`.
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Final

from ....exceptions import DMPInvalidResponseError
from ....model.programming import OutputGroup
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, NumberedPage, fixed_layout, template_fields
from ...replies import Data
from ._rows import bounded, convert, decode_page, output

_STOP: Final = 600
_LAST: Final = 20
_RECORD_END: Final = "\x1e"
_TAIL: Final = "---"
"""The tail's first 3 bytes; its 4th is ``-`` or an output selector's first character."""
_TAIL_LAST: Final = frozenset("-0123456789DGF")
"""The tail's 4th byte: ``-``, or a digit, ``D``, ``G`` or ``F`` (formatter ``0x800364e4``)."""
_SLOTS: Final = tuple(f"out_num{slot}" for slot in range(1, 9))
_TEMPLATE: Final = "aaacccdddeeefffggghhhiiijjj"
"""Remote Link's ``aaacccdddeeefffggghhhiiijjjb`` without ``b`` (``NAME``, the ``0x1E``-terminated tail)."""

OUTPUT_GROUP_ITEMS: Final[Mapping[str, str]] = {
    "a": "number",
    **dict(zip("cdefghij", _SLOTS, strict=True)),
}
"""Field id (Remote Link's, lower case) by layout letter."""

OUTPUT_GROUP_LAYOUTS: Final = LayoutTable(
    name="output_groups",
    entries=(
        (
            range(1, _STOP),
            fixed_layout("output_groups_v1", *template_fields(_TEMPLATE, OUTPUT_GROUP_ITEMS)),
        ),
    ),
    build=dict[str, str],
    fallback=False,
)
"""``?ZG`` row layout; the 6xx line, levels 600 and up, is refused."""


def _group(fields: Mapping[str, str]) -> OutputGroup:
    slots = (convert(fields, "ZG", slot, output) for slot in _SLOTS)
    return OutputGroup(
        number=convert(fields, "ZG", "number", bounded(_LAST)),
        outputs=tuple(selector for selector in slots if selector is not None),
        name=fields["name"],
    )


def decode_output_group_page(data: Data, *, level: FirmwareLevel) -> NumberedPage[OutputGroup]:
    """Decode one ``*ZG`` reply: groups from the requested number up to a 150-byte budget, then a 4-byte tail.

    The tail is ``---`` and one more byte: ``-``, or the first character of the last examined (unlisted)
    group's first output, which the firmware formats there before skipping the group (**[bench]**, open
    item 7).

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout.

    Returns:
        The page (no row when the body is only the tail); a malformed row (short, non-digit or out-of-range number,
        bad output selector) is counted in ``skipped`` and its number still sets ``last_number``.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not a ``*ZG`` page ending in its 4-byte tail.
    """
    rows, end, tail = data.payload.rpartition(_RECORD_END)
    if len(tail) != len(_TAIL) + 1 or not tail.startswith(_TAIL) or tail[-1] not in _TAIL_LAST:
        raise DMPInvalidResponseError("*ZG page without its 4-byte tail")
    page = replace(data, payload=rows + end)
    return decode_page(page, "ZG", level=level, layouts=OUTPUT_GROUP_LAYOUTS, build=_group)
