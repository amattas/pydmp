"""``?Za`` area programming rows (docs/protocol.md "Programming pages ``?Z…``").

Fixed width 23 (firmware 100-180), 24, 24, 27, then 28 (202 and later): :data:`AREA_LAYOUTS`. Offset 15 is
the two-man-rule flag below 182 and the dual-authority letter from 182.
"""

from typing import Final

from ...layouts import LayoutTable, fixed_layout

_STOP: Final = 600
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
)
"""``?Za`` row layouts by firmware level (none below 100; levels 600 and above use the newest)."""
