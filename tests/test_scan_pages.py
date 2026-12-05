"""``*WB``, ``*WA`` and ``*WQ`` page decoding (docs/protocol.md "Zones ``?WB``", "Areas ``?WA<aa>``",
"Outputs ``?WQ<sss>``")."""

import pytest

from pydmp.exceptions import DMPInvalidResponseError
from pydmp.model.snapshot import AreaInfo, OutputInfo, ZoneInfo
from pydmp.model.state import AreaState, OutputState, ZoneState
from pydmp.wire.pages.scans import (
    ScanPage,
    decode_wa_page,
    decode_wb_page,
    decode_wq_page,
)
from tests.pages import page_payload

RS = "\x1e"
ARMED, DISARMED = AreaState.ARMED, AreaState.DISARMED


def _zone(number: int, name: str, state: ZoneState) -> ZoneInfo:
    return ZoneInfo(number=number, name=name, state=state)


def _area(number: int, name: str, state: AreaState, flags: str = "") -> AreaInfo:
    """An area whose flags are named by letter: ``a`` in alarm, ``s`` in schedule, ``l`` late."""
    return AreaInfo(
        number=number,
        name=name,
        state=state,
        in_alarm="a" in flags,
        in_schedule="s" in flags,
        late="l" in flags,
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            f"*WBA001DMAIN{RS}L001NFRONT{RS}L002OBACK{RS}L003SGARAGE{RS}L004XHALL{RS}L005LPATIO{RS}L006MSHED{RS}-",
            ScanPage(
                records=(
                    _zone(1, "FRONT", ZoneState.NORMAL),
                    _zone(2, "BACK", ZoneState.OPEN),
                    _zone(3, "GARAGE", ZoneState.SHORT),
                    _zone(4, "HALL", ZoneState.BYPASSED),
                    _zone(5, "PATIO", ZoneState.LOW_BATTERY),
                    _zone(6, "SHED", ZoneState.MISSING),
                ),
                end=False,
            ),
            id="zone-letters (Zones ?WB: X N L S O M)",
        ),
        pytest.param(
            f"*WBL007-DEN{RS}-",
            ScanPage(records=(_zone(7, "DEN", ZoneState.UNUSED),), end=False),
            id="unused-dash (Zones ?WB: a fourth state writes nothing, leaving -)",
        ),
        pytest.param(
            f"*WBA002AUPSTAIRS{RS}L010NBED{RS}-",
            ScanPage(records=(_zone(10, "BED", ZoneState.NORMAL),), end=False),
            id="header-consumed-armed (Zones ?WB: area header A + area + A)",
        ),
        pytest.param(
            f"*WBA032DGARAGE{RS}L020NDOOR{RS}-",
            ScanPage(records=(_zone(20, "DOOR", ZoneState.NORMAL),), end=False),
            id="header-consumed-disarmed (Zones ?WB: area header A + area + D, emitted before its first zone)",
        ),
        pytest.param(
            f"*WBL501NSMOKE{RS}L502NCO{RS}-",
            ScanPage(
                records=(
                    _zone(501, "SMOKE", ZoneState.NORMAL),
                    _zone(502, "CO", ZoneState.NORMAL),
                ),
                end=False,
            ),
            id="24h-phase (Zones ?WB: f=Y lists 24-hour zones outside any area group, with no header)",
        ),
        pytest.param(
            f"*WBL999N{RS}-",
            ScanPage(records=(_zone(999, "", ZoneState.NORMAL),), end=False),
            id="empty-name (Zones ?WB: zone + status + name)",
        ),
        pytest.param(
            "*WB-",
            ScanPage(records=(), end=True),
            id="end-page (Zones ?WB: the only end-of-list signal is the empty page *WB-)",
        ),
        pytest.param(
            f"*WBL0x1NBAD{RS}L002ZBAD{RS}A033DBAD{RS}L000NBAD{RS}L00{RS}L003NGOOD{RS}-",
            ScanPage(records=(_zone(3, "GOOD", ZoneState.NORMAL),), end=False, skipped=5),
            id="skip-malformed (Zones ?WB: bad digits, letter Z, area 033, zone 000, short record)",
        ),
        pytest.param(
            f"*WBL002ZBAD{RS}-",
            ScanPage(records=(), end=False, skipped=1),
            id="all-bad-not-end (Zones ?WB: only *WB- ends the scan)",
        ),
        pytest.param(
            f"*WBL001NFRONT{RS}",
            DMPInvalidResponseError,
            id="missing-tail-raises (Zones ?WB: every page ends in -)",
        ),
    ],
)
def test_decode_wb_page(body: str, expected: ScanPage[ZoneInfo] | type[Exception]) -> None:
    payload = page_payload(body, "WB")
    if isinstance(expected, type):
        with pytest.raises(expected):
            decode_wb_page(payload)
        return
    assert decode_wb_page(payload) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            f"*WA01N---MAIN{RS}02YY--UP{RS}03B-Y-SHOP{RS}04Y--YYARD{RS}--",
            ScanPage(
                records=(
                    _area(1, "MAIN", DISARMED),
                    _area(2, "UP", ARMED, "a"),
                    _area(3, "SHOP", ARMED, "s"),
                    _area(4, "YARD", ARMED, "l"),
                ),
                end=False,
                resume=4,
            ),
            id="status-and-flags (Areas ?WA<aa>: N disarmed, Y/B armed, f2-f4 Y)",
        ),
        pytest.param(
            f"*WA05N---OFFICE{RS}06YYN-STORE{RS}--",
            ScanPage(
                records=(_area(5, "OFFICE", DISARMED), _area(6, "STORE", ARMED, "a")),
                end=False,
                resume=6,
            ),
            id="unset-flags (Reply: unwritten buffer bytes are -; only Y sets a flag, other bytes unconfirmed)",
        ),
        pytest.param(
            "*WA--",
            ScanPage(records=(), end=True),
            id="end-page (Areas ?WA<aa>: loop until the reply is exactly *WA--)",
        ),
        pytest.param(
            f"*WA07Q---BAD{RS}33N---BAD{RS}0xN---BAD{RS}08N--{RS}09N---GOOD{RS}--",
            ScanPage(records=(_area(9, "GOOD", DISARMED),), end=False, skipped=4, resume=9),
            id="skip-malformed (Areas ?WA<aa>: status Q, area 33, non-digit aa, short row)",
        ),
        pytest.param(
            f"*WA07Q---BAD{RS}--",
            ScanPage(records=(), end=False, skipped=1, resume=7),
            id="all-bad-not-end (Areas ?WA<aa>: only exactly *WA-- ends the loop; the walk resumes after aa 07)",
        ),
        pytest.param(
            f"*WA01N---MAIN{RS}-",
            DMPInvalidResponseError,
            id="missing-tail-raises (Areas ?WA<aa>: up to 10 rows + --)",
        ),
    ],
)
def test_decode_wa_page(body: str, expected: ScanPage[AreaInfo] | type[Exception]) -> None:
    payload = page_payload(body, "WA")
    if isinstance(expected, type):
        with pytest.raises(expected):
            decode_wa_page(payload)
        return
    assert decode_wa_page(payload) == expected


def _output(selector: str, name: str, state: OutputState) -> OutputInfo:
    number = int(selector) if selector.isdigit() else None
    return OutputInfo(selector=selector, number=number, name=name, state=state)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            f"*WQ001SSIREN{RS}002OSTROBE{RS}---",
            ScanPage(
                records=(
                    _output("001", "SIREN", OutputState.STEADY),
                    _output("002", "STROBE", OutputState.OFF),
                ),
                end=False,
            ),
            id="named_row (Outputs ?WQ<sss>: <sss><letter><name> + 0x1E, then ---)",
        ),
        pytest.param(
            f"*WQ003O{RS}450P{RS}---",
            ScanPage(
                records=(
                    _output("003", "", OutputState.OFF),
                    _output("450", "", OutputState.PULSE),
                ),
                end=False,
            ),
            id="unnamed_4char (Outputs ?WQ<sss>: unnamed outputs give 4-char rows)",
        ),
        pytest.param(
            f"*WQ500SLX{RS}D01SFRONT DOOR{RS}---",
            ScanPage(
                records=(
                    _output("500", "LX", OutputState.STEADY),
                    _output("D01", "FRONT DOOR", OutputState.STEADY),
                ),
                end=False,
            ),
            id="door_dnn (Outputs ?WQ<sss>: sss is 3 digits or Dnn; a door has no number)",
        ),
        pytest.param(
            f"*WQ004TBELL{RS}005WLIGHT{RS}---",
            ScanPage(
                records=(
                    _output("004", "BELL", OutputState.TEMPORAL),
                    _output("005", "LIGHT", OutputState.WINK),
                ),
                end=False,
            ),
            id="letters_t_w (Outputs ?WQ<sss>: T temporal, W wink)",
        ),
        pytest.param(
            f"*WQ006aPANIC{RS}480tTEST{RS}---",
            ScanPage(
                records=(
                    _output("006", "PANIC", OutputState.PANIC_ALARM),
                    _output("480", "TEST", OutputState.PANIC_TEST),
                ),
                end=False,
            ),
            id="panic_a_t (Outputs ?WQ<sss>: a / t panic alarm / panic test)",
        ),
        pytest.param(
            "*WQ---",
            ScanPage(records=(), end=True),
            id="empty_page (Outputs ?WQ<sss>: 0 rows + --- ends the walk)",
        ),
        pytest.param(
            f"*WQ001ABOGUS{RS}F05SFAV{RS}000SX{RS}0\xb22SODD{RS}003MMOM{RS}002SGOOD{RS}---",
            ScanPage(
                records=(_output("002", "GOOD", OutputState.STEADY),),
                end=False,
                skipped=5,
            ),
            id=(
                "bad_record_skipped (Outputs ?WQ<sss>: A is no output letter, F05, 000 and "
                "a non-ASCII digit are no ?WQ selector, M is a command-only mode; the rest is kept)"
            ),
        ),
        pytest.param(
            f"*WQ001SSIREN{RS}",
            DMPInvalidResponseError,
            id="missing_tail_raises (Outputs ?WQ<sss>: every page ends in ---)",
        ),
    ],
)
def test_decode_wq_page(body: str, expected: ScanPage[OutputInfo] | type[Exception]) -> None:
    payload = page_payload(body, "WQ")
    if isinstance(expected, type):
        with pytest.raises(expected):
            decode_wq_page(payload)
        return
    assert decode_wq_page(payload) == expected
