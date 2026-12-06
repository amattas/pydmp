"""Self-tests of the pydmp.testing pagers (``?WB``, ``?WA``, ``?WQ``) against literal docs/protocol.md bytes."""

from __future__ import annotations

import pytest

from pydmp.testing import FakeArea, FakeOutput, FakeZone, Scenario

from .fake_client import LOGIN, MakeFake, raw_exchange

WB_SCENARIO = Scenario(
    areas=(FakeArea(1, "PERIMETER", armed=True), FakeArea(2, "INTERIOR"), FakeArea(3, "GARAGE")),
    zones=(
        FakeZone(1, "FRONT DOOR"),
        FakeZone(2, "BACK DOOR", status="O"),
        FakeZone(5, "HALL", area=2, zone_type="IN", status="X"),
        FakeZone(9, "SMOKE", zone_type="FI"),
    ),
    outputs=(),
)
WB_24H = b"*WBL009NSMOKE\x1e-"
WB_AREA1 = b"*WBA001APERIMETER\x1eL001NFRONT DOOR\x1eL002OBACK DOOR\x1e-"
WB_AREA2 = b"*WBA002DINTERIOR\x1eL005XHALL\x1e-"
WB_END = b"*WB-"
WA_SCENARIO = Scenario(
    areas=(
        FakeArea(1, "PERIMETER", armed=True, alarm=True),
        FakeArea(2, "INTERIOR", schedule=True),
        FakeArea(3, "GARAGE", armed=True, burglary=True, late=True),
    ),
    zones=(FakeZone(1, "FRONT DOOR"),),
    outputs=(),
)
TWELVE_ZONES = Scenario(
    areas=(FakeArea(1, "MAIN"),), zones=tuple(FakeZone(n, f"Z{n:02d}") for n in range(1, 13)), outputs=()
)
TWELVE_AREAS = Scenario(areas=tuple(FakeArea(n, f"A{n:02d}") for n in range(1, 13)), zones=(), outputs=())
WQ_SCENARIO = Scenario(
    areas=(FakeArea(1, "MAIN"),),
    zones=(),
    outputs=(
        FakeOutput("D01", "FRONT DOOR"),
        FakeOutput("500", "LIGHT", state="T"),
        FakeOutput("001", "SIREN", state="S"),
        FakeOutput("002"),
        FakeOutput("450", "BELL", state="P"),
    ),
)
THIRTEEN_OUTPUTS = Scenario(
    areas=(FakeArea(1, "MAIN"),),
    zones=(),
    outputs=tuple(FakeOutput(f"{n:03d}") for n in (*range(1, 7), *range(450, 457))),
)


@pytest.mark.parametrize(
    ("scenario", "requests", "expected", "violations"),
    [
        pytest.param(
            WB_SCENARIO,
            [b"?WB**Y001"],
            [WB_24H],
            0,
            id="Zones ?WB: f=Y lists 24-hour zones first, without an area header",
        ),
        pytest.param(
            WB_SCENARIO,
            [b"?WB**N001"],
            [WB_AREA1],
            0,
            id="Zones ?WB: other f skips the 24-hour phase; area header before its first zone",
        ),
        pytest.param(
            WB_SCENARIO,
            [b"?WB**Y001", b"?WB", b"?WB", b"?WB"],
            [WB_24H, WB_AREA1, WB_AREA2, WB_END],
            0,
            id="Zones ?WB: a new area starts a page, zone-less area absent, end *WB-",
        ),
        pytest.param(
            WB_SCENARIO,
            [b"?WB02Y001", b"?WB", b"?WB"],
            [WB_24H, WB_AREA2, WB_END],
            0,
            id="Zones ?WB: ?WB<aa> filters to one area after the 24-hour phase",
        ),
        pytest.param(
            WB_SCENARIO,
            [b"?WB**N002"],
            [b"*WBA001APERIMETER\x1eL002OBACK DOOR\x1e-"],
            0,
            id="Zones ?WB: zzz is the start zone",
        ),
        pytest.param(
            Scenario(
                areas=(FakeArea(1, "MAIN"),),
                zones=(FakeZone(9, "SMOKE", zone_type="FI"), FakeZone(21, "KEYPAD"), FakeZone(500, "LX")),
                outputs=(),
            ),
            [b"?WB**Y000", b"?WB**N015", b"?WB**N499"],
            [WB_END, WB_END, WB_END],
            0,
            id="Zones ?WB: zzz=000 or an invalid zone (k5, below LX-Bus) returns an empty page",
        ),
        pytest.param(
            TWELVE_ZONES,
            [b"?WB**N001", b"?WB", b"?WB"],
            [
                b"*WBA001DMAIN\x1eL001NZ01\x1eL002NZ02\x1eL003NZ03\x1eL004NZ04\x1eL005NZ05\x1eL006NZ06\x1e"
                b"L007NZ07\x1eL008NZ08\x1eL009NZ09\x1eL010NZ10\x1e-",
                b"*WBL011NZ11\x1eL012NZ12\x1e-",
                WB_END,
            ],
            0,
            id="Zones ?WB: at most 11 records per page",
        ),
        pytest.param(
            WB_SCENARIO,
            [b"?WB**N001", b"?WA01", b"?WB", b"?WB"],
            [WB_AREA1, b"*WA01Y---PERIMETER\x1e02N---INTERIOR\x1e03N---GARAGE\x1e--", WB_AREA2, WB_END],
            1,
            id="Framing/Session: ?WA inside a ?WB scan is a violation",
        ),
        pytest.param(
            WB_SCENARIO,
            [b"?WB**N001", b"?WX", b"?WB", b"?WB"],
            # Inventory ?WX counts the programmed objects: WB_SCENARIO's 3 areas and 4 zones.
            [WB_AREA1, b"*WX1030040000000000000", WB_AREA2, WB_END],
            1,
            id="Framing/Session: ?WX inside a ?WB scan is a violation",
        ),
        pytest.param(
            WB_SCENARIO,
            [b"?WB**N001", b"!V0", b"!V2ABCD1234", b"?WA01"],
            [WB_AREA1, b"+V", b"+V02" + b"00001" * 4, b"*WA01Y---PERIMETER\x1e02N---INTERIOR\x1e03N---GARAGE\x1e--"],
            0,
            id="Framing/Session: logout ends the ?WB scan cursor",
        ),
        pytest.param(
            WA_SCENARIO,
            [b"?WA01", b"?WA04"],
            [b"*WA01YY--PERIMETER\x1e02N-Y-INTERIOR\x1e03B--YGARAGE\x1e--", b"*WA--"],
            0,
            id="Areas ?WA: status, flags, zone-less area listed, end *WA--",
        ),
        pytest.param(
            TWELVE_AREAS,
            [b"?WA01", b"?WA11", b"?WA13"],
            [
                b"*WA01N---A01\x1e02N---A02\x1e03N---A03\x1e04N---A04\x1e05N---A05\x1e06N---A06\x1e"
                b"07N---A07\x1e08N---A08\x1e09N---A09\x1e10N---A10\x1e--",
                b"*WA11N---A11\x1e12N---A12\x1e--",
                b"*WA--",
            ],
            0,
            id="Areas ?WA: at most 10 rows, loop ?WA<last+1>",
        ),
        pytest.param(
            WQ_SCENARIO,
            [b"?WQ002"],
            [b"*WQ002O\x1e450PBELL\x1e500TLIGHT\x1eD01OFRONT DOOR\x1e---"],
            0,
            id="Outputs ?WQ: from the selector inclusive, walk order, doors last, unnamed 4-char row",
        ),
        pytest.param(
            THIRTEEN_OUTPUTS,
            [b"?WQ001", b"?WQ454", b"?WQ456"],
            [
                b"*WQ001O\x1e002O\x1e003O\x1e004O\x1e005O\x1e006O\x1e450O\x1e451O\x1e452O\x1e453O\x1e454O\x1e---",
                b"*WQ454O\x1e455O\x1e456O\x1e---",
                b"*WQ456O\x1e---",
            ],
            0,
            id="Outputs ?WQ [bench] open item 4: re-send of the last selector restarts inclusive",
        ),
        pytest.param(WQ_SCENARIO, [b"?WQ", b"?WQ000"], [b"*WQ---", b"*WQ---"], 0, id="Outputs ?WQ: bare and 000 empty"),
        pytest.param(
            WQ_SCENARIO,
            [b"?WB9*Y001", b"?WA1", b"?WQD1", b"?WQ12"],
            [b"--", b"--", b"--", b"--"],
            0,
            id="Framing/Reply: malformed ?WB/?WA/?WQ selector -> --, no ?WB cursor opened",
        ),
        # Hand-derived: account 1, user 0001, key ABCD1234, seed 2 ^ 0x9F = 0x9D, ks 4E 27 13 09 04 82 41 A0 50 A8 D4
        # 6A B5; code 12 34 FF FF FF FF -> 5C 13 EC F6 FB 7D, PIN 56 FF FF -> 17 5F AF, profiles 1 255 255 255 ->
        # 169 043 149 074. Profile 000 is always listed as the zero record (doors 001 x 4, empty name). Profile 001:
        # areas 1, 2 -> nibble 0b0011 reversed -> C0000000.
        pytest.param(
            Scenario(),
            [b"?P=0000", b"?P=0002", b"?U000", b"?U101"],
            [
                b"*P=00015C13ECF6FB7D175FAF169043149074000000----YNN000000TEST USER\x1e----",
                b"*P=----",
                b"*U000" + b"0" * 49 + b"001001001001\x1e"
                b"001C0000000C0000000000FFFF0F00----------------000000000000000000MASTER\x1e----",
                b"*U----",
            ],
            1,
            id="?P= / ?U: obfuscated user row, ---- fill on every reply, ?U above 100 is a violation",
        ),
    ],
)
async def test_fake_pages(
    make_fake_panel: MakeFake, *, scenario: Scenario, requests: list[bytes], expected: list[bytes], violations: int
) -> None:
    fake = make_fake_panel(scenario)
    replies = await raw_exchange(fake, [LOGIN, *(b"@    1" + body + b"\r" for body in requests)])
    assert replies[0].startswith(b"\x02@     1+V02")
    assert replies[1:] == [b"\x02@     1" + body + b"\r\x00" for body in expected]
    assert len(fake.take_violations()) == violations
