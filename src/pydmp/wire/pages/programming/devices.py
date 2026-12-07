"""``?ZF`` device programming rows (docs/protocol.md "Programming pages ``?Z…``").

Fixed width 50 (firmware < 202), 51, then 52 (211 and later): :data:`DEVICE_LAYOUTS`.
"""

from collections.abc import Mapping
from typing import Final

from ....model.programming import DeviceProgramming
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, NumberedPage, fixed_layout
from ...replies import Data
from ._rows import areas, bounded, convert, decode_page, raw

_STOP: Final = 600
_DEVICE_NUMBER: Final = bounded(96)
_BASE: Final = (
    ("number", 2),
    ("type", 1),
    ("fire_exit", 1),
    ("public_dr", 1),
    ("acc_areas", 8),
    ("egr_areas", 8),
    ("strk_time", 3),
    ("output_grp", 1),
    ("override", 1),
    ("auto_force", 1),
    ("disp_areas", 8),
    ("strike_dly", 1),
    ("door_rts", 1),
    ("door_force", 1),
    ("prg_734", 1),
    ("_39", 1),
    ("serial_num", 8),
    ("supv_time", 1),
    ("comm_type", 1),
)
_V202: Final = (*_BASE, ("private_dr", 1))

DEVICE_LAYOUTS: Final = LayoutTable(
    name="devices",
    entries=(
        (range(1, 202), fixed_layout("devices_v1", *_BASE)),
        (range(202, 211), fixed_layout("devices_v202", *_V202)),
        (range(211, _STOP), fixed_layout("devices_v211", *_V202, ("freq1100t", 1))),
    ),
    build=dict[str, str],
    fallback=False,
)
"""``?ZF`` row layouts by firmware level (the 6xx line, levels 600 and up, has its own layouts and is refused)."""


def _device(fields: Mapping[str, str]) -> DeviceProgramming:
    return DeviceProgramming(
        number=convert(fields, "ZF", "number", _DEVICE_NUMBER),
        name=fields["name"],
        access_areas=convert(fields, "ZF", "acc_areas", areas),
        egress_areas=convert(fields, "ZF", "egr_areas", areas),
        serial=fields["serial_num"],
        fields=raw(fields),
    )


def decode_device_page(data: Data, *, level: FirmwareLevel) -> NumberedPage[DeviceProgramming]:
    """Decode one ``*ZF`` reply: up to 4 devices, then ``--``.

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout (once per page).

    Returns:
        The page; a malformed row (short, number not 1-96, bad area mask) is counted in ``skipped`` and its
        number still sets ``last_number``.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not a ``*ZF`` page ending in a ``-`` fill.
    """
    return decode_page(data, "ZF", level=level, layouts=DEVICE_LAYOUTS, build=_device)
