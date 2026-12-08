from itertools import pairwise

import pytest

from pydmp.exceptions import DMPInvalidResponseError, DMPUnsupportedFirmwareError
from pydmp.model import programming as model
from pydmp.model.programming import (
    AreaProgramming,
    BadZones,
    DeviceProgramming,
    DualAuthority,
    OutputProgramming,
    ZoneProgramming,
    ZoneType,
)
from pydmp.model.snapshot import FirmwareLevel
from pydmp.wire import layouts as layout_module
from pydmp.wire.layouts import NumberedPage
from pydmp.wire.pages import programming
from pydmp.wire.replies import Data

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
        pytest.param(
            "OUTPUT_GROUP_LAYOUTS",
            [(1, 600, 27)],
            {213: {"number": (0, 3), "out_num1": (3, 3), "out_num2": (6, 3), "out_num8": (24, 3)}},
            id="ZG [Programming pages ?ZG]",
        ),
        pytest.param(
            "KEY_FOB_LAYOUTS",
            [(1, 600, 78)],
            {
                213: {"number": (0, 3), "user_num": (3, 5), "kf_serial": (8, 8), "sup_time": (16, 1)}
                | {"buttons": (17, 1), "action_b1": (18, 2), "areas_b1": (20, 8), "press_tm1": (28, 1)}
                | {"output_b1": (29, 3), "out_act_b1": (32, 1), "action_b4": (33, 2), "action_b2": (48, 2)}
                | {"action_b3": (63, 2), "out_act_b3": (77, 1)},
            },
            id="ZK [Programming pages ?ZK]",
        ),
        pytest.param(
            "HOLIDAY_LAYOUTS",
            [(100, 600, 5)],
            {213: {"class": (0, 1), "date": (1, 4)}},
            id="ZH [Programming pages ?ZH]",
        ),
        pytest.param(
            "OUTPUT_OPTIONS_LAYOUTS",
            [(1, 114, 59), (114, 183, 74), (183, 191, 77), (191, 192, 80), (192, 600, 83)],
            {
                213: {"cutoff_out": (0, 2), "cutoff_tim": (2, 2), "comm_fail": (4, 3), "disarm_out": (52, 3)}
                | {"heat_saver": (55, 2), "burglary": (59, 3), "hm_per_out": (65, 3), "zonemn_out": (80, 3)},
                150: {"burglary": None, "hm_per_out": (65, 3), "sleep_out": (71, 3), "co_out": None},
            },
            id="ZQ [Programming pages ?ZQ]",
        ),
        pytest.param("template_fields", [], {}, id="template-noncontiguous-raises (and an unknown letter)"),
    ],
)
def test_layout_widths_match_reference(
    table: str,
    widths: list[tuple[int, int, int]],
    anchors: dict[int, dict[str, tuple[int, int]]],
) -> None:
    if table == "template_fields":  # the import-time guard on a mistyped Remote Link template
        for template in ("aab-a", "aaq"):
            with pytest.raises(ValueError, match="template"):
                layout_module.template_fields(template, {"a": "X", "b": "Y"})
        return
    layouts = getattr(programming, table)
    assert [(levels.start, levels.stop, layout.length) for levels, layout in layouts.entries] == widths
    for _, layout in layouts.entries:
        names = [spec.name for spec in layout.fields]
        assert len(names) == len(set(names))
        assert "name" not in names
        assert layout.named is (table not in _UNNAMED)
        spans = sorted((spec.start, spec.start + spec.width) for spec in layout.fields)
        assert all(end <= start for (_, end), (start, _) in pairwise(spans))
        assert spans[-1][1] <= layout.length
    for level, expected in anchors.items():
        fields = {spec.name: (spec.start, spec.width) for spec in layouts.select(FirmwareLevel(level)).fields}
        assert {name: fields.get(name) for name in expected} == expected
    # The 6xx line has its own layouts: no newest-layout fallback past the last range.
    with pytest.raises(DMPUnsupportedFirmwareError):
        layouts.select(FirmwareLevel(widths[-1][1]))


# KAT rows typed from docs/protocol.md "Programming pages ``?Z…``" as (field id, text) pairs in row order; the
# row is their concatenation (offsets in comments), ``_`` keys are unused positions. No library layout code.
type Pairs = tuple[tuple[str, str], ...]

_RS = "\x1e"
_UNNAMED = frozenset({"KEY_FOB_LAYOUTS", "HOLIDAY_LAYOUTS", "OUTPUT_OPTIONS_LAYOUTS"})


def _row(pairs: Pairs, name: str) -> str:
    return "".join(text for _, text in pairs) + name + _RS


def _fields(pairs: Pairs) -> dict[str, str]:
    return {key: text for key, text in pairs if not key.startswith("_")}


def _zone_pairs(number: str, kind: str, *, area: str, armed: str, wireless: str, serial: str) -> Pairs:
    return (
        ("number", number),  # 0
        ("type", kind),  # 3
        ("area_list", area),  # 5
        ("swgr_byps", "N"),  # 7
        ("prewarn", "80000000"),  # 8
        ("retard", "N"),  # 16
        ("facpslave", "N"),  # 17
        ("prior_zn", "N"),  # 18
        ("armd_areas", armed),  # 19
        ("wireless", wireless),  # 27
        ("rptareaacc", "02"),  # 28
        ("do_act_msg", "-"),  # 30
        ("do_out_num", "000"),  # 31
        ("do_out_act", "-"),  # 34
        ("ds_act_msg", "-"),  # 35
        ("ds_out_num", "000"),  # 36
        ("ds_out_act", "-"),  # 39
        ("ao_act_msg", "A"),  # 40
        ("ao_out_num", "005"),  # 41
        ("ao_out_act", "P"),  # 44
        ("as_act_msg", "-"),  # 45
        ("as_out_num", "000"),  # 46
        ("as_out_act", "-"),  # 49
        ("ent_dly", "1"),  # 50
        ("fst_respns", "N"),  # 51
        ("_52", "1"),  # 52
        ("cross_zn", "N"),  # 53
        ("wl_chk_in", "C"),  # 54
        ("intrnl_con", "N"),  # 55
        ("eol_res", "-"),  # 56
        ("norm_opn", "N"),  # 57
        ("serial_no", serial),  # 58
        ("contact_no", "1"),  # 66
        ("supv_tm_se", "3"),  # 67
        ("wl_led_en", "Y"),  # 68
        ("wl_con_no", "N"),  # 69
        ("wl_dis_dis", "N"),  # 70
        ("wl_pulse", "4"),  # 71
        ("wl_sense", "L"),  # 72
        ("rt_stat", "Y"),  # 73
        ("_74", "---"),  # 74
        ("folow_area", "00"),  # 77
        ("zn_act_dys", "000"),  # 79
        ("traffic_ct", "N"),  # 82, >= 109
    )


_ZONE_V213_TAIL: Pairs = (
    ("chime_snd", "1"),  # 83
    ("wl_pet_imm", "N"),  # 84
    ("lockdown", "N"),  # 85
    ("_86", "-"),  # 86
    ("compwire", "N"),  # 87
    ("exp_sn", "0000000000"),  # 88; name at 98
)
_ZONE_501 = (*_zone_pairs("501", "EX", area="02", armed="--------", wireless="Y", serial="01234567"), *_ZONE_V213_TAIL)
_ZONE_502 = (*_zone_pairs("502", "ZZ", area="02", armed="--------", wireless="Y", serial="01234568"), *_ZONE_V213_TAIL)
_ZONE_000 = (*_zone_pairs("000", "NT", area="01", armed="--------", wireless="-", serial="--------"), *_ZONE_V213_TAIL)
_ZONE_007 = _zone_pairs("007", "AR", area="01", armed="C8000001", wireless="-", serial="--------")  # 83 wide


def _zone_501() -> ZoneProgramming:
    return ZoneProgramming(
        number=501,
        name="BACK DOOR",
        zone_type=ZoneType.EXIT,
        area=2,
        armed_areas=(),
        wireless=True,
        wireless_serial="01234567",
        fields=_fields(_ZONE_501),
    )


def _area_pairs(number: str, bad: str, rule: tuple[str, str]) -> Pairs:
    return (
        ("number", number),  # 0
        ("acct_num", "12345"),  # 2
        ("auto_arm", "N"),  # 7
        ("bad_zn", bad),  # 8
        ("auto_disrm", "Y"),  # 9
        ("status_out", "000"),  # 10
        ("bnk_sf_vlt", "N"),  # 13
        ("comn_area", "N"),  # 14
        rule,  # 15: two_man (< 182) or dual_auth
        ("arm_first", "N"),  # 16
        ("late_out", "000"),  # 17
        ("latearmdly", "060"),  # 20
        ("op_cl_rpt", "Y"),  # 23, >= 181
    )


_AREA_01 = (*_area_pairs("01", "B", ("dual_auth", "A")), ("burg_out", "001"), ("card_pin", "N"))  # name at 28
_AREA_02 = _area_pairs("02", "R", ("two_man", "Y"))  # name at 24

_OUTPUT_001: Pairs = (
    ("number", "001"),  # 0
    ("serial_num", "01234567"),  # 3
    ("out_supv", "3"),  # 11
    ("rt_stat", "Y"),  # 12
    ("tripwbell", "N"),  # 13; name at 14
)
_OUTPUT_002: Pairs = (
    ("number", "002"),
    ("serial_num", "--------"),  # wired: unwritten
    ("out_supv", "-"),
    ("rt_stat", "N"),
    ("tripwbell", "N"),
)


def _device_pairs(number: str, access: str) -> Pairs:
    return (
        ("number", number),  # 0
        ("type", "1"),  # 2
        ("fire_exit", "N"),  # 3
        ("public_dr", "N"),  # 4
        ("acc_areas", access),  # 5
        ("egr_areas", "00000000"),  # 13
        ("strk_time", "005"),  # 21
        ("output_grp", "N"),  # 24
        ("override", "N"),  # 25
        ("auto_force", "N"),  # 26
        ("disp_areas", "C0000000"),  # 27
        ("strike_dly", "5"),  # 35
        ("door_rts", "Y"),  # 36
        ("door_force", "N"),  # 37
        ("prg_734", "N"),  # 38
        ("_39", "-"),  # 39
        ("serial_num", "--------"),  # 40
        ("supv_time", "0"),  # 48
        ("comm_type", "K"),  # 49; name at 50 (< 202)
    )


_DEVICE_01 = (*_device_pairs("01", "80000000"), ("private_dr", "N"), ("freq1100t", "0"))  # name at 52
_DEVICE_02 = _device_pairs("02", "--------")


# ?ZG: number, then 8 output selectors (``000`` none; ``Dnn`` door, ``Gnn`` group, ``Fnn`` favorite); name at 27.
def _group_pairs(number: str, *outputs: str) -> Pairs:
    return (("number", number), *((f"out_num{n}", text) for n, text in enumerate(outputs, 1)))


_GROUP_001 = _group_pairs("001", "001", "D01", *("000",) * 6)
_GROUP_003 = _group_pairs("003", "G02", "F01", "450", "000", "005", "000", "000", "000")

# ?ZK: 78-character records, no name: number, user (32000 none), serial (00000000 none), supervision, button
# count, then 15-character buttons top, bottom, left, right: action, areas (?U mask), press time, output, output
# action.
_FOB_401 = "".join(
    (
        "401" + "00012" + "05012345" + "1" + "4",
        "01" + "80000000" + "0" + "001" + "S",  # top: arming, area 1, short, output 001, steady
        "02" + "C0000000" + "1" + "000" + "O",  # bottom: disarming, areas 1 and 2, long, no output
        "05" + "00000001" + "0" + "D01" + "P",  # left: panic, area 32, door 1, pulse
        "00" + "00000000" + "0" + "G02" + "T",  # right: unused, group 2, toggle
    )
)
_FOB_402 = "402" + "32000" + "00000000" + "0" + "1" + ("00" + "00000000" + "0" + "000" + "O") * 4


# ?ZH1: 20 cells of class letter, day, month (slots 1-20); A0000 is an empty slot, day 32 and class Q are malformed.
_HOLIDAYS_1 = "A2512" + "A0000" + "B0407" + "C3202" + "Q0101" + "A0000" * 15


# ?ZQ: cutoff mask (2 hex, ?U digit rule), cutoff minutes, 17 output selectors, heat and cool temperatures (00 off),
# then by level: burglary, AC fail (59), home/perimeter, all/away, sleep (65), CO (74), lockdown (77), zone mon (80).
_ZQ_FIXED = "".join(
    (
        "C0" + "15",  # cutoff outputs 1 and 2, 15 minutes
        "001" + "002" + "000" + "D01",  # comm fail, fire, fire trouble, ambush
        "000" + "000" + "G01" + "000" + "000" + "000" + "003",  # entry .. sensor reset
        "F01" + "000" + "000" + "000" + "000" + "000",  # panic .. disarmed
        "68" + "00",  # heat saver 68, cool saver off
    )
)
_ZQ_213 = _ZQ_FIXED + "------" + "004" + "005" + "---" + "006" + "000" + "007"  # 59-64 never written by v213
_ZQ_150 = "00" + "00" + "000" * 17 + "00" + "00" + "------" + "010" + "011" + "012"


def _output_options(level: int) -> object:
    from pydmp.model.output_options import OutputAssignments, OutputOptions

    if level == 150:
        return OutputOptions(
            cutoff_outputs=(),
            cutoff_minutes=0,
            heat_saver_temperature=None,
            cool_saver_temperature=None,
            assignments=OutputAssignments(home_perimeter="010", all_away="011", sleep="012"),
        )
    return OutputOptions(
        cutoff_outputs=(1, 2),
        cutoff_minutes=15,
        heat_saver_temperature=68,
        cool_saver_temperature=None,
        assignments=OutputAssignments(
            comm_fail="001",
            fire_alarm="002",
            ambush="D01",
            ready="G01",
            sensor_reset="003",
            panic_alarm="F01",
            home_perimeter="004",
            all_away="005",
            carbon_monoxide="006",
            zone_monitor="007",
        ),
    )


def _key_fob_401() -> object:
    button = model.KeyFobButton
    return model.KeyFob(
        number=401,
        user_number=12,
        serial="05012345",
        supervision="1",
        button_count=4,
        buttons=(
            button(position="top", action="01", areas=(1,), press_time="0", output="001", output_action="S"),
            button(position="bottom", action="02", areas=(1, 2), press_time="1", output=None, output_action="O"),
            button(position="left", action="05", areas=(32,), press_time="0", output="D01", output_action="P"),
            button(position="right", action="00", areas=(), press_time="0", output="G02", output_action="T"),
        ),
    )


def _numbered(pairs: Pairs, number: str) -> Pairs:
    """The same row under another number (out-of-range numbers: areas 1-32, outputs 001-999, devices 01-96)."""
    return (("number", number), *pairs[1:])


@pytest.mark.parametrize(
    ("decoder", "reply", "level", "expected"),
    [
        pytest.param(
            "decode_zone_page",
            Data("ZL", _row(_ZONE_501, "BACK DOOR")),
            213,
            NumberedPage(records=(_zone_501(),), last_number=501),
            id="zl-v213",
        ),
        pytest.param(
            "decode_zone_page",
            Data("Zl", _row(_ZONE_007, "ARM KEY") + "---"),
            171,
            NumberedPage(
                records=(
                    ZoneProgramming(
                        number=7,
                        name="ARM KEY",
                        zone_type=ZoneType.ARMING,
                        area=1,
                        armed_areas=(1, 2, 5, 32),
                        wireless=False,
                        wireless_serial="--------",
                        fields=_fields(_ZONE_007),
                    ),
                ),
                last_number=7,
            ),
            id="zl-v171",
        ),
        pytest.param(
            "decode_zone_page",
            Data("Zl", _row(_ZONE_000, "NONE") + _row(_ZONE_501, "BACK DOOR") + _row(_ZONE_502, "ODD") + "---"),
            213,
            NumberedPage(records=(_zone_501(),), last_number=502, skipped=2),
            id="zl-malformed-skipped (zone 000, unknown type code)",
        ),
        pytest.param(
            "decode_area_page",
            Data("Za", _row(_AREA_01, "OFFICE") + "--"),
            202,
            NumberedPage(
                records=(
                    AreaProgramming(
                        number=1,
                        name="OFFICE",
                        account="12345",
                        bad_zones=BadZones.BYPASS,
                        dual_authority=DualAuthority.ALL,
                        late_arm_delay=60,
                        fields=_fields(_AREA_01),
                    ),
                ),
                last_number=1,
            ),
            id="za-v202",
        ),
        pytest.param(
            "decode_area_page",
            Data("Za", _row(_AREA_02, "SHOP") + "--"),
            181,
            NumberedPage(
                records=(
                    AreaProgramming(
                        number=2,
                        name="SHOP",
                        account="12345",
                        bad_zones=BadZones.REFUSE,
                        dual_authority=None,
                        late_arm_delay=60,
                        fields=_fields(_AREA_02),
                    ),
                ),
                last_number=2,
            ),
            id="za-v181",
        ),
        pytest.param(
            "decode_area_page",
            Data("Za", _row(_numbered(_AREA_01, "00"), "ZERO") + _row(_numbered(_AREA_01, "33"), "HIGH") + "--"),
            202,
            NumberedPage(records=(), last_number=33, skipped=2),
            id="za-number-out-of-range-skipped (areas 1-32)",
        ),
        pytest.param(
            "decode_output_page",
            Data("Zi", _row(_OUTPUT_001, "SIREN") + _row(_OUTPUT_002, "STROBE") + "----"),
            213,
            NumberedPage(
                records=(
                    OutputProgramming(number=1, name="SIREN", serial="01234567", fields=_fields(_OUTPUT_001)),
                    OutputProgramming(number=2, name="STROBE", serial="--------", fields=_fields(_OUTPUT_002)),
                ),
                last_number=2,
            ),
            id="zi",
        ),
        pytest.param(
            "decode_output_page",
            Data("Zi", _row(_numbered(_OUTPUT_001, "000"), "ZERO") + _row(_numbered(_OUTPUT_001, "D01"), "DOOR") + "-"),
            213,
            NumberedPage(records=(), last_number=None, skipped=2),
            id="zi-unnumbered-rows-skipped (outputs 001-999; a Dnn key ends the walk, open item 7)",
        ),
        pytest.param(
            "decode_device_page",
            Data("ZF", _row(_DEVICE_01, "FRONT DOOR") + "--"),
            211,
            NumberedPage(
                records=(
                    DeviceProgramming(
                        number=1,
                        name="FRONT DOOR",
                        access_areas=(1,),
                        egress_areas=(),
                        serial="--------",
                        fields=_fields(_DEVICE_01),
                    ),
                ),
                last_number=1,
            ),
            id="zf-v211",
        ),
        pytest.param(
            "decode_device_page",
            Data("ZF", _row(_DEVICE_02, "LOBBY") + "--"),
            201,
            NumberedPage(
                records=(
                    DeviceProgramming(
                        number=2,
                        name="LOBBY",
                        access_areas=(),
                        egress_areas=(),
                        serial="--------",
                        fields=_fields(_DEVICE_02),
                    ),
                ),
                last_number=2,
            ),
            id="zf-v201",
        ),
        pytest.param(
            "decode_output_group_page",
            Data("ZG", _row(_GROUP_001, "LIGHTS") + _row(_GROUP_003, "SIRENS") + "----"),
            213,
            lambda: NumberedPage(
                records=(
                    model.OutputGroup(number=1, outputs=("001", "D01"), name="LIGHTS"),
                    model.OutputGroup(number=3, outputs=("G02", "F01", "450", "005"), name="SIRENS"),
                ),
                last_number=3,
            ),
            id="ZG-v213 [Programming pages ?ZG]",
        ),
        pytest.param(
            "decode_output_group_page",
            Data("ZG", _row(_GROUP_001, "LIGHTS") + "---G"),
            213,
            lambda: NumberedPage(
                records=(model.OutputGroup(number=1, outputs=("001", "D01"), name="LIGHTS"),), last_number=1
            ),
            id="zg-tail-selector (4th tail byte: the last examined group's first selector)",
        ),
        pytest.param(
            "decode_output_group_page",
            Data("ZG", "---0"),
            213,
            NumberedPage(records=(), last_number=None),
            id="zg-empty",
        ),
        pytest.param(
            "decode_output_group_page",
            Data("ZG", _row(_GROUP_001, "LIGHTS") + "--0-"),
            213,
            DMPInvalidResponseError,
            id="zg-tail-raises",
        ),
        pytest.param(
            "decode_output_group_page",
            Data("ZG", _row(_GROUP_001, "LIGHTS") + "---X"),
            213,
            DMPInvalidResponseError,
            id="zg-tail-last-byte-raises (neither - nor an output selector's first character)",
        ),
        pytest.param(
            "decode_key_fob_page",
            Data("ZK", _FOB_401 + "402" + _FOB_401[3:-1] + "Z" + "---"),
            213,
            lambda: NumberedPage(records=(_key_fob_401(),), last_number=402, skipped=1),
            id="ZK-v213 [Programming pages ?ZK] (output action Z, not in OPSMFT, skipped)",
        ),
        pytest.param("decode_key_fob_page", Data("ZK", _FOB_401), 213, DMPInvalidResponseError, id="zk-no-fill-raises"),
        pytest.param(
            "decode_key_fob_page", Data("ZK", _FOB_401 + "XYZ"), 213, DMPInvalidResponseError, id="zk-tail-raises"
        ),
        pytest.param(
            "decode_key_fob_page",
            Data("ZK", _FOB_402 + "403" + _FOB_401[3:46] + "---"),
            213,
            lambda: NumberedPage(
                records=(
                    model.KeyFob(
                        number=402,
                        user_number=None,
                        serial=None,
                        supervision="0",
                        button_count=1,
                        buttons=tuple(
                            model.KeyFobButton(
                                position=position,
                                action="00",
                                areas=(),
                                press_time="0",
                                output=None,
                                output_action="O",
                            )
                            for position in ("top", "bottom", "left", "right")
                        ),
                    ),
                ),
                last_number=403,
                skipped=1,
            ),
            id="zk-truncated-skipped (user 32000 and serial 00000000 read as none)",
        ),
        pytest.param(
            "decode_holiday_half",
            Data("ZH1", _HOLIDAYS_1),
            213,
            lambda: NumberedPage(
                records=(
                    model.Holiday(number=1, holiday_class="A", month=12, day=25),
                    model.Holiday(number=3, holiday_class="B", month=7, day=4),
                ),
                last_number=20,
                skipped=2,
            ),
            id="ZH1-v213 [Programming pages ?ZH] (A0000 empty, day 32 and class Q skipped)",
        ),
        pytest.param(
            "decode_holiday_half",
            Data("ZH2", _HOLIDAYS_1[:95]),
            213,
            DMPInvalidResponseError,
            id="zh-short-raises",
        ),
        pytest.param(
            "decode_output_options",
            Data("ZQ", _ZQ_213),
            213,
            lambda: _output_options(213),
            id="ZQ-v213 [Programming pages ?ZQ] (59-64 unwritten, sleep unwritten)",
        ),
        pytest.param(
            "decode_output_options",
            Data("ZQ", _ZQ_150),
            150,
            lambda: _output_options(150),
            id="ZQ-v114-182 [Programming pages ?ZQ] (dash gap and later roles are None)",
        ),
        pytest.param(
            "decode_output_options", Data("ZQ", _ZQ_213[:80]), 213, DMPInvalidResponseError, id="zq-short-raises"
        ),
        pytest.param(
            "decode_output_options",
            Data("ZQ", "02" + _ZQ_213[2:]),
            213,
            DMPInvalidResponseError,
            id="zq-cutoff-above-6-raises (mask 02 names output 7)",
        ),
        pytest.param(
            "decode_device_page",
            Data("ZF", _row(_numbered(_DEVICE_01, "00"), "ZERO") + _row(_numbered(_DEVICE_01, "97"), "HIGH") + "--"),
            211,
            NumberedPage(records=(), last_number=97, skipped=2),
            id="zf-number-out-of-range-skipped (devices 01-96)",
        ),
    ],
)
def test_programming_page_decode(decoder: str, reply: object, level: int, expected: object) -> None:
    # PR 19 rows give the expected value as a thunk so a missing record class fails the row, not collection.
    decode = getattr(programming, decoder)
    if expected is DMPInvalidResponseError:
        with pytest.raises(DMPInvalidResponseError):
            decode(reply, level=FirmwareLevel(level))
        return
    want = expected() if callable(expected) else expected
    assert decode(reply, level=FirmwareLevel(level)) == want
