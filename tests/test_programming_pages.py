from itertools import pairwise

import pytest

from pydmp.model.snapshot import FirmwareLevel
from pydmp.wire.pages import programming

# Expected tables typed from docs/protocol.md "Programming pages ``?Z…``": (first level, stop, fixed width)
# per range, and (offset, width) anchors per level.
_ZONE_WIDTHS = [
    (1, 109, 82),
    (109, 172, 83),
    (172, 181, 85),
    (181, 191, 86),
    (191, 211, 87),
    (211, 213, 88),
    (213, 600, 98),
]
_AREA_WIDTHS = [
    (100, 181, 23),
    (181, 182, 24),
    (182, 191, 24),
    (191, 202, 27),
    (202, 600, 28),
]


@pytest.mark.parametrize(
    ("table", "widths", "anchors"),
    [
        pytest.param(
            "ZONE_LAYOUTS",
            _ZONE_WIDTHS,
            {
                213: {
                    "number": (0, 3),
                    "type": (3, 2),
                    "area_list": (5, 2),
                    "armd_areas": (19, 8),
                }
                | {"wireless": (27, 1), "serial_no": (58, 8), "exp_sn": (88, 10)},
                108: {"zn_act_dys": (79, 3), "folow_area": (77, 2)},
            },
            id="zl-programming-pages",
        ),
        pytest.param(
            "AREA_LAYOUTS",
            _AREA_WIDTHS,
            {
                213: {
                    "acct_num": (2, 5),
                    "bad_zn": (8, 1),
                    "dual_auth": (15, 1),
                    "latearmdly": (20, 3),
                }
                | {"burg_out": (24, 3), "card_pin": (27, 1)},
                181: {"two_man": (15, 1), "op_cl_rpt": (23, 1)},
            },
            id="za-programming-pages",
        ),
        pytest.param(
            "OUTPUT_LAYOUTS",
            [(1, 600, 14)],
            {
                213: {
                    "number": (0, 3),
                    "serial_num": (3, 8),
                    "out_supv": (11, 1),
                    "tripwbell": (13, 1),
                }
            },
            id="zi-programming-pages",
        ),
        pytest.param(
            "DEVICE_LAYOUTS",
            [(1, 202, 50), (202, 211, 51), (211, 600, 52)],
            {
                213: {
                    "acc_areas": (5, 8),
                    "egr_areas": (13, 8),
                    "disp_areas": (27, 8),
                    "serial_num": (40, 8),
                }
                | {"comm_type": (49, 1), "private_dr": (50, 1), "freq1100t": (51, 1)},
            },
            id="zf-programming-pages",
        ),
    ],
)
def test_layout_widths_match_reference(
    table: str,
    widths: list[tuple[int, int, int]],
    anchors: dict[int, dict[str, tuple[int, int]]],
) -> None:
    layouts = getattr(programming, table)
    assert [(levels.start, levels.stop, layout.length) for levels, layout in layouts.entries] == widths
    for _, layout in layouts.entries:
        names = [spec.name for spec in layout.fields]
        assert len(names) == len(set(names))
        assert "name" not in names
        assert layout.named
        spans = sorted((spec.start, spec.start + spec.width) for spec in layout.fields)
        assert all(end <= start for (_, end), (start, _) in pairwise(spans))
        assert spans[-1][1] <= layout.length
    for level, expected in anchors.items():
        fields = {spec.name: (spec.start, spec.width) for spec in layouts.select(FirmwareLevel(level)).fields}
        assert {name: fields.get(name) for name in expected} == expected
