"""``?ZL``/``?Zl`` zone programming rows (docs/protocol.md "Programming pages ``?Z…``").

Fixed width 82 (firmware < 109), 83, 85, 86, 87, 88, then 98 (213 and later): :data:`ZONE_LAYOUTS`.
"""

from collections.abc import Mapping
from typing import Final

from ....model.programming import ZoneProgramming, ZoneType
from ....model.snapshot import FirmwareLevel
from ...layouts import LayoutTable, NumberedPage, fixed_layout
from ...replies import Data
from ._rows import areas, bounded, convert, decode_page, flag, number, raw

_STOP: Final = 600
_ZONE_NUMBER: Final = bounded(999)
_OUTPUT_ACTION: Final = (("act_msg", 1), ("out_num", 3), ("out_act", 1))
_BASE: Final = (
    ("number", 3),
    ("type", 2),
    ("area_list", 2),
    ("swgr_byps", 1),
    ("prewarn", 8),
    ("retard", 1),
    ("facpslave", 1),
    ("prior_zn", 1),
    ("armd_areas", 8),
    ("wireless", 1),
    ("rptareaacc", 2),
    *((f"{prefix}_{name}", width) for prefix in ("do", "ds", "ao", "as") for name, width in _OUTPUT_ACTION),
    ("ent_dly", 1),
    ("fst_respns", 1),
    ("_52", 1),
    ("cross_zn", 1),
    ("wl_chk_in", 1),
    ("intrnl_con", 1),
    ("eol_res", 1),
    ("norm_opn", 1),
    ("serial_no", 8),
    ("contact_no", 1),
    ("supv_tm_se", 1),
    ("wl_led_en", 1),
    ("wl_con_no", 1),
    ("wl_dis_dis", 1),
    ("wl_pulse", 1),
    ("wl_sense", 1),
    ("rt_stat", 1),
    ("_74", 3),
    ("folow_area", 2),
    ("zn_act_dys", 3),
)
_V109: Final = (*_BASE, ("traffic_ct", 1))
_V172: Final = (*_V109, ("chime_snd", 1), ("wl_pet_imm", 1))
_V181: Final = (*_V172, ("lockdown", 1))
_V191: Final = (*_V181, ("_86", 1))
_V211: Final = (*_V191, ("compwire", 1))
_V213: Final = (*_V211, ("exp_sn", 10))

ZONE_LAYOUTS: Final = LayoutTable(
    name="zones",
    entries=(
        (range(1, 109), fixed_layout("zones_v1", *_BASE)),
        (range(109, 172), fixed_layout("zones_v109", *_V109)),
        (range(172, 181), fixed_layout("zones_v172", *_V172)),
        (range(181, 191), fixed_layout("zones_v181", *_V181)),
        (range(191, 211), fixed_layout("zones_v191", *_V191)),
        (range(211, 213), fixed_layout("zones_v211", *_V211)),
        (range(213, _STOP), fixed_layout("zones_v213", *_V213)),
    ),
    build=dict[str, str],
    fallback=False,
)
"""``?ZL``/``?Zl`` row layouts by firmware level (Remote Link's ranges).

The 6xx line, levels 600 and up, has its own layouts and is refused.
"""

_ROOTS: Final = ("ZL", "Zl")


def _zone(fields: Mapping[str, str]) -> ZoneProgramming:
    return ZoneProgramming(
        number=convert(fields, "ZL", "number", _ZONE_NUMBER),
        name=fields["name"],
        zone_type=convert(fields, "ZL", "type", ZoneType),
        area=convert(fields, "ZL", "area_list", number),
        armed_areas=convert(fields, "ZL", "armd_areas", areas),
        wireless=flag(fields["wireless"]),
        wireless_serial=fields["serial_no"],
        fields=raw(fields),
    )


def decode_zone_page(data: Data, *, level: FirmwareLevel) -> NumberedPage[ZoneProgramming]:
    """Decode one ``*ZL`` (one zone) or ``*Zl`` (up to 2 zones, then ``---``) reply.

    Args:
        data: The reply.
        level: The panel's firmware level, which selects the layout (once per page).

    Returns:
        The page; a malformed row (short, number 000, non-digit area, unknown type code, bad area mask) is
        counted in ``skipped`` and its number still sets ``last_number``.

    Raises:
        DMPUnsupportedFirmwareError: If no layout covers ``level``.
        DMPInvalidResponseError: If the reply is not a ``*ZL``/``*Zl`` page ending in a ``-`` fill.
    """
    root = data.root if data.root in _ROOTS else _ROOTS[-1]
    return decode_page(data, root, level=level, layouts=ZONE_LAYOUTS, build=_zone)
