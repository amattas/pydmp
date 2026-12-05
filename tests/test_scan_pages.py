"""``*WB`` and ``*WA`` page decoding (docs/protocol.md "Zones ``?WB``", "Areas ``?WA<aa>``")."""

import pytest
from pydmp.model.snapshot import ZoneInfo
from pydmp.model.state import ZoneState
from pydmp.wire.pages.scans import ScanPage, decode_wb_page

from pydmp.exceptions import DMPInvalidResponseError
from tests.pages import page_payload

RS = "\x1e"


def _zone(number: int, name: str, state: ZoneState) -> ZoneInfo:
    return ZoneInfo(number=number, name=name, state=state)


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
            f"*WBA032DGARAGE{RS}-",
            ScanPage(records=(), end=False),
            id="header-consumed-disarmed (Zones ?WB: area header A + area + D, never an end page)",
        ),
        pytest.param(
            f"*WBL501NSMOKE{RS}L502NCO{RS}A001DMAIN{RS}L001NFRONT{RS}-",
            ScanPage(
                records=(
                    _zone(501, "SMOKE", ZoneState.NORMAL),
                    _zone(502, "CO", ZoneState.NORMAL),
                    _zone(1, "FRONT", ZoneState.NORMAL),
                ),
                end=False,
            ),
            id="24h-before-header (Zones ?WB: f=Y lists 24-hour zones outside any area group)",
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
            ScanPage(
                records=(_zone(3, "GOOD", ZoneState.NORMAL),), end=False, skipped=5
            ),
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
def test_decode_wb_page(
    body: str, expected: ScanPage[ZoneInfo] | type[Exception]
) -> None:
    payload = page_payload(body, "WB")
    if isinstance(expected, type):
        with pytest.raises(expected):
            decode_wb_page(payload)
        return
    assert decode_wb_page(payload) == expected
