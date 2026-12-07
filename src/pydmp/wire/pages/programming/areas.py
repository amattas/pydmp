"""``?Za`` area programming rows (docs/protocol.md "Programming pages ``?Z…``").

Fixed width 23 (firmware 100-180), 24, 24, 27, then 28 (202 and later): :data:`AREA_LAYOUTS`. Offset 15 is
the two-man-rule flag below 182 and the dual-authority letter from 182.
"""

from collections.abc import Mapping
from typing import Final

from ....model.programming import AreaProgramming, BadZones, DualAuthority
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, NumberedPage, fixed_layout
from ...replies import Data
from ._rows import bounded, convert, decode_page, number, raw

_STOP: Final = 600
_AREA_NUMBER: Final = bounded(32)
_HEAD: Final = (
    ("number", 2),
    ("acct_num", 5),
    ("auto_arm", 1),
    ("bad_zn", 1),
    ("auto_disrm", 1),
    ("status_out", 3),
    ("bnk_sf_vlt", 1),
    ("comn_area", 1),
)
_TAIL: Final = (("arm_first", 1), ("late_out", 3), ("latearmdly", 3))
_TWO_MAN: Final = (*_HEAD, ("two_man", 1), *_TAIL)
_DUAL_AUTH: Final = (*_HEAD, ("dual_auth", 1), *_TAIL, ("op_cl_rpt", 1))
_V191: Final = (*_DUAL_AUTH, ("burg_out", 3))

AREA_LAYOUTS: Final = LayoutTable(
    name="areas",
    entries=(
        (range(100, 181), fixed_layout("areas_v100", *_TWO_MAN)),
        (range(181, 182), fixed_layout("areas_v181", *_TWO_MAN, ("op_cl_rpt", 1))),
        (range(182, 191), fixed_layout("areas_v182", *_DUAL_AUTH)),
        (range(191, 202), fixed_layout("areas_v191", *_V191)),
        (range(202, _STOP), fixed_layout("areas_v202", *_V191, ("card_pin", 1))),
    ),
    build=dict[str, str],
    fallback=False,
)
"""``?Za`` row layouts by firmware level.

None below 100; the 6xx line, levels 600 and up, has its own layouts and is refused.
"""


def _dual_authority(fields: Mapping[str, str]) -> DualAuthority | None:
    return convert(fields, "Za", "dual_auth", DualAuthority) if "dual_auth" in fields else None


def _area(fields: Mapping[str, str]) -> AreaProgramming:
    return AreaProgramming(
        number=convert(fields, "Za", "number", _AREA_NUMBER),
        name=fields["name"],
        account=fields["acct_num"],
        bad_zones=convert(fields, "Za", "bad_zn", BadZones),
        dual_authority=_dual_authority(fields),
        late_arm_delay=convert(fields, "Za", "latearmdly", number),
        fields=raw(fields),
    )


def decode_area_page(data: Data, *, level: FirmwareLevel) -> NumberedPage[AreaProgramming]:
    """Decode one ``*Za`` reply: up to 6 areas, then ``--``.

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout (once per page).

    Returns:
        The page; a malformed row (short, number not 1-32, non-digit delay, unknown bad-zones or
        dual-authority letter) is counted in ``skipped`` and its number still sets ``last_number``.

    Raises:
        DMPUnsupportedFirmwareError: If ``level`` is below 100 (no ``?Za`` layout).
        DMPInvalidResponseError: If the reply is not a ``*Za`` page ending in a ``-`` fill.
    """
    return decode_page(data, "Za", level=level, layouts=AREA_LAYOUTS, build=_area)
