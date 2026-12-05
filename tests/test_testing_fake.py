"""Self-tests of the pydmp.testing fake panel against literal docs/protocol.md bytes.

Expected replies are byte literals from the reference, never produced by the fake's own helpers, so a
framing bug in the fake cannot hide behind itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace

import pytest

from pydmp.testing import FakeArea, FakeOutput, FakePanel, FakeZone, Scenario
from pydmp.testing.crc import crc16_arc
from pydmp.testing.frames import data, nak

from .bench import PanelTarget, select_bench_target

MakeFake = Callable[..., FakePanel]

ONE_AREA = Scenario(areas=(FakeArea(1, "MAIN"),), zones=(), outputs=())
LOGIN = b"@    1!V2ABCD1234\r"
H = b"@    1!H\r"
BANNER = b"\x02@     1+V020000100001\r\x00"
PLUS_V = b"\x02@     1+V\r\x00"
STAR_H = b"\x02@     1*H\r\x00"
SILENCE = b""
_SILENCE_WAIT = 0.2


async def _read_reply(reader: asyncio.StreamReader) -> bytes:
    try:
        frame = await asyncio.wait_for(reader.readuntil(b"\r"), _SILENCE_WAIT)
    except TimeoutError:
        return SILENCE
    try:
        return frame + await asyncio.wait_for(reader.readexactly(1), 0.05)
    except TimeoutError:
        return frame


Step = bytes | Callable[[FakePanel], object]


async def _raw_exchange(fake: FakePanel, steps: Sequence[Step]) -> list[bytes]:
    """Write each bytes step in one write (or call the control) and read the next frame that comes back.

    An empty bytes step writes nothing and only reads the next frame.
    """
    reader, writer = await asyncio.open_connection(fake.host, fake.port)
    replies = []
    try:
        for step in steps:
            if isinstance(step, bytes):
                writer.write(step)
                await writer.drain()
            else:
                step(fake)
            replies.append(await _read_reply(reader))
    finally:
        writer.close()
        await writer.wait_closed()
    return replies


@pytest.mark.parametrize(
    ("scenario", "nul", "steps", "expected", "violations"),
    [
        pytest.param(ONE_AREA, True, [H], [PLUS_V], 0, id="Framing/Session: pre-login non-V frame -> +V"),
        pytest.param(
            replace(ONE_AREA, login_required=False),
            True,
            [H, LOGIN],
            [STAR_H, BANNER],
            0,
            id="Framing/Session [bench] open item 1: no login required, implicit login",
        ),
        pytest.param(ONE_AREA, True, [LOGIN, H], [BANNER, STAR_H], 0, id="Login !V2 +V0 banner; Keep-alive !H *H"),
        pytest.param(
            ONE_AREA,
            True,
            [b"@    1!V2ABCD1235\r", b"@    1!V2ABCD123\r", H],
            [b"\x02@     1-VC\r\x00", b"\x02@     1-VC\r\x00", PLUS_V],
            0,
            id="Login !V2: wrong or 7-byte key -VC, session reset",
        ),
        pytest.param(
            replace(ONE_AREA, login_allowed=False),
            True,
            [LOGIN, H],
            [b"\x02@     1-VA\r\x00", PLUS_V],
            0,
            id="Login !V2: listener does not allow login -VA",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, LOGIN],
            [BANNER, b"\x02@     1-VB\r\x00"],
            0,
            id="Login !V2 [bench] open item 2: second !V2 on a logged-in session -VB",
        ),
        pytest.param(
            replace(ONE_AREA, busy=True), True, [LOGIN], [b"\x02@     1-VB\r\x00"], 0, id="Login !V2: busy -VB"
        ),
        pytest.param(
            ONE_AREA,
            True,
            [b"@    2!V2ABCD1234\r"],
            [b"\x02@     1-VU\r\x00"],
            0,
            id="Framing/Request: account mismatch with V root -VU",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, b"@    2!H\r", b"#    1!H\r", H],
            [BANNER, SILENCE, SILENCE, STAR_H],
            0,
            id="Framing/Request: account mismatch or missing @, other root dropped",
        ),
        pytest.param(ONE_AREA, True, [b"@00001!V2ABCD1234\r"], [BANNER], 0, id="Framing/Request: a space reads as 0"),
        pytest.param(
            ONE_AREA,
            False,
            [LOGIN, H],
            [b"\x02@     1+V020000100001\r", b"\x02@     1*H\r"],
            0,
            id="Framing/Reply [bench] open item 1: trailing NUL optional",
        ),
        pytest.param(
            ONE_AREA, True, [LOGIN, b"@    1!V0\r", H], [BANNER, PLUS_V, PLUS_V], 0, id="Logout !V0: +V, session reset"
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, b"@    1?WD\r"],
            [BANNER, b"\x02@     1--\r\x00"],
            0,
            id="Framing/Reply: unhandled -> --",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, FakePanel.expire_session, H],
            [BANNER, PLUS_V, PLUS_V],
            0,
            id="Framing/Session [bench] open item 2: idle expiry sends unsolicited +V and logs out",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, H + H, H],
            [BANNER, b"\x02@     1--\r\x00", STAR_H],
            1,
            id="Framing/Request: two requests in one read are one frame",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, lambda fake: fake.script("!H"), H, H],
            [BANNER, SILENCE, SILENCE, STAR_H],
            0,
            id="FakePanel.script: no replies answers one request with silence",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, lambda fake: fake.script("!H", "*H", "+X"), H, b""],
            [BANNER, SILENCE, STAR_H, b"\x02@     1+X\r\x00"],
            0,
            id="FakePanel.script: several replies answer one request in order",
        ),
    ],
)
async def test_fake_session_rules(
    make_fake_panel: MakeFake,
    *,
    scenario: Scenario,
    nul: bool,
    steps: list[Step],
    expected: list[bytes],
    violations: int,
) -> None:
    fake = make_fake_panel(scenario, nul=nul)
    assert await _raw_exchange(fake, steps) == expected
    sent = b"".join(step for step in steps if isinstance(step, bytes))
    assert fake.requests == tuple(part + b"\r" for part in sent.split(b"\r")[:-1])
    assert len(fake.take_violations()) == violations


async def test_fake_restart_serves_a_clean_panel() -> None:
    # Context manager; stop() is idempotent; a restarted fake has forgotten hold() and unused scripts.
    fake = FakePanel(ONE_AREA)
    with fake:
        fake.hold()
        fake.script("!V2", "-VA")
    fake.stop()
    with fake:
        assert await _raw_exchange(fake, [LOGIN]) == [BANNER]


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        pytest.param(nak("1", "VC"), b"\x02@     1-VC\r\x00", id="Framing/Reply: nak -VC, header @ SP AAAAA"),
        pytest.param(
            data("12345", "WQ", ["001OSIREN"], "---", nul=False),
            b"\x02@ 12345*WQ001OSIREN\x1e---\r",
            id="Outputs ?WQ: data rows end in 0x1E, fixed tail, NUL optional",
        ),
    ],
)
def test_frame_builders_known_answer(frame: bytes, expected: bytes) -> None:
    assert frame == expected


@pytest.mark.parametrize(
    ("data", "crc"),
    [
        pytest.param(b"123456789", 0xBB3D, id="CRC-16/ARC catalogue check value"),
        pytest.param(b"", 0x0000, id="empty input is the initial value"),
    ],
)
def test_crc16_arc_known_answer(data: bytes, crc: int) -> None:
    assert crc16_arc(data) == crc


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
            id="Zones ?WB [bench] open item 4: a new area starts a page, zone-less area absent, end *WB-",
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
        pytest.param(WB_SCENARIO, [b"?WB**Y000"], [WB_END], 0, id="Zones ?WB: zzz=000 returns an empty page"),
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
            [WB_AREA1, b"--", WB_AREA2, WB_END],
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
            id="Areas ?WA [bench] open item 4: status, flags, zone-less area listed, end *WA--",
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
    ],
)
async def test_fake_pages(
    make_fake_panel: MakeFake, *, scenario: Scenario, requests: list[bytes], expected: list[bytes], violations: int
) -> None:
    fake = make_fake_panel(scenario)
    replies = await _raw_exchange(fake, [LOGIN, *(b"@    1" + body + b"\r" for body in requests)])
    assert replies[0].startswith(b"\x02@     1+V02")
    assert replies[1:] == [b"\x02@     1" + body + b"\r\x00" for body in expected]
    assert len(fake.take_violations()) == violations


@pytest.mark.parametrize(
    ("build", "error"),
    [
        pytest.param(lambda: FakeArea(0, "A"), "area must be 1-32", id="Capacity: areas 1-32"),
        pytest.param(lambda: FakeArea(1, "x" * 33), "at most 32 printable", id="Framing/Reply: names up to 32"),
        pytest.param(lambda: FakeArea(1, "A\x1e"), "at most 32 printable", id="Framing/Reply: names printable"),
        pytest.param(lambda: FakeArea(1, " A"), "trimmed", id="Framing/Reply: names trimmed, leading space"),
        pytest.param(lambda: FakeZone(1, "Z "), "trimmed", id="Framing/Reply: names trimmed, trailing space"),
        pytest.param(lambda: FakeArea(1, "A", burglary=True), "armed status", id="Areas ?WA: B is an armed status"),
        pytest.param(lambda: FakeZone(1, "Z", zone_type="ZZ"), "zone type", id="Programming ?ZL: zone type code"),
        pytest.param(lambda: FakeZone(1, "Z", status="Q"), "zone type or status", id="Zones ?WB: status character"),
        pytest.param(lambda: FakeZone(10, "Z"), None, id="Limits: zones 1-10 on-board"),
        pytest.param(lambda: FakeZone(164, "Z"), None, id="Limits: zones k1-k4 for keypad-bus device 16"),
        pytest.param(lambda: FakeZone(500, "Z"), None, id="Limits: zones 500+ LX-Bus"),
        pytest.param(lambda: FakeZone(15, "Z"), "zone number", id="Limits: zone k5 does not exist"),
        pytest.param(lambda: FakeZone(20, "Z"), "zone number", id="Limits: zone k0 does not exist"),
        pytest.param(lambda: FakeZone(171, "Z"), "zone number", id="Limits: no keypad-bus device 17"),
        pytest.param(lambda: FakeZone(499, "Z"), "zone number", id="Limits: below LX-Bus 500"),
        pytest.param(lambda: FakeOutput("01"), "3 digits", id="Outputs ?WQ: 3-digit selector"),
        pytest.param(lambda: FakeOutput("007"), "output ranges", id="Outputs ?WQ: 007 outside the output ranges"),
        pytest.param(lambda: FakeOutput("D97"), "output ranges", id="Outputs ?WQ: doors D01-D96"),
        pytest.param(lambda: FakeOutput("001", state="Z"), "state letter", id="Outputs ?WQ: state letter"),
        pytest.param(lambda: Scenario(account="123456"), "1-5 digits", id="Framing/Request: account 1-5 digits"),
        pytest.param(lambda: Scenario(key="ABCD123"), "exactly 8", id="Login !V2: key exactly 8 bytes"),
        pytest.param(
            lambda: Scenario(areas=(FakeArea(1, "A"), FakeArea(1, "B"))), "duplicate area", id="Areas ?WA: unique"
        ),
        pytest.param(
            lambda: Scenario(zones=(FakeZone(1, "Z", area=3),)), "zone's area", id="Zones ?WB: zone area enabled"
        ),
    ],
)
def test_scenario_validation(build: Callable[[], object], error: str | None) -> None:
    # A scenario can only describe what a real panel could report.
    if error is None:
        build()
        return
    with pytest.raises(ValueError, match=error):
        build()


BENCH_ENV = {"PYDMP_BENCH_HOST": "192.0.2.10", "PYDMP_BENCH_ACCOUNT": "1", "PYDMP_BENCH_KEY": "ABCD1234"}


@pytest.mark.parametrize(
    ("bench", "marked", "environ", "expected"),
    [
        pytest.param(False, True, BENCH_ENV, None, id="env alone -> fake"),
        pytest.param(True, False, BENCH_ENV, pytest.fail.Exception, id="--bench, unmarked test -> error"),
        pytest.param(True, True, {}, pytest.UsageError, id="--bench without env -> usage error"),
        pytest.param(True, True, BENCH_ENV, PanelTarget("192.0.2.10", 2011, "1", "ABCD1234"), id="all three -> XR150"),
    ],
)
def test_bench_target_selection(
    *, bench: bool, marked: bool, environ: dict[str, str], expected: PanelTarget | type[BaseException] | None
) -> None:
    if isinstance(expected, type):
        with pytest.raises(expected):
            select_bench_target(bench=bench, marked=marked, environ=environ)
        return
    assert select_bench_target(bench=bench, marked=marked, environ=environ) == expected
