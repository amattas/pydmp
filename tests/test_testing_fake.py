"""Self-tests of the pydmp.testing fake panel against literal docs/protocol.md bytes.

Expected replies are byte literals from the reference, never produced by the fake's own helpers, so a
framing bug in the fake cannot hide behind itself. Pager rows live in ``test_testing_pages.py``.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from pydmp.testing import FakeArea, FakeOutput, FakePanel, FakeZone, Scenario
from pydmp.testing.crc import crc16_arc
from pydmp.testing.frames import data, nak
from pydmp.testing.s3 import s3_body, s3_frame
from pydmp.testing.scenario import DEFAULT_PROFILES, TEST_USER

from . import history_rows
from .bench import PanelTarget, select_bench_target
from .fake_client import (
    BANNER,
    LOGIN,
    PLUS_V,
    REFERENCE_S3_BODY,
    REFERENCE_S3_FRAME,
    SILENCE,
    STAR_H,
    H,
    MakeFake,
    Step,
    raw_exchange,
)

if TYPE_CHECKING:
    from collections.abc import Callable

ONE_AREA = Scenario(areas=(FakeArea(1, "MAIN"),), zones=(), outputs=())
PLUS_Q, MINUS_Q = b"\x02@     1+Q\r\x00", b"\x02@     1-Q\r\x00"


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
            ONE_AREA,
            True,
            [b"@    1!V2ABCD12345\r", H],
            [b"\x02@     1-VC\r\x00", PLUS_V],
            0,
            id="Login !V2 interpretation: 9-byte key -VC (the reference states only an 8-byte compare)",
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
            replace(ONE_AREA, history_rows=(history_rows.ALARM,)),
            True,
            [LOGIN, b"@    1?EMX0006000000\r"],
            [BANNER, b"\x02@     1+EM00001143005120426605\r\x00"],
            0,
            id="Get time / event history ?EM<m>: a letter other than D selects the standard buffer",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, b"@    1?ZH3\r"],
            [BANNER, b"\x02@     1*ZH3" + b"A0000" * 20 + b"\r\x00"],
            0,
            id="?ZH1 / ?ZH2: a variant other than 1 is echoed and reads the second half",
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
            id="Framing/Request: two requests in one read -> violation (fake answers one --)",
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
        pytest.param(
            replace(ONE_AREA, outputs=(FakeOutput("001", "SIREN"),)),
            True,
            [LOGIN, b"@    1!Q001S\r", b"@    1!Q999S\r", b"@    1!QF05S\r", b"@    1!QG01S\r", b"@    1!Q000O\r"],
            [BANNER, PLUS_Q, MINUS_Q, PLUS_Q, MINUS_Q, PLUS_Q],
            0,
            id="Outputs !Q: +Q for a listed output, a favorite F01-F20 and !Q000O, else -Q [bench] open item 6",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, b"@    1!", b"H\r"],
            [BANNER, SILENCE, STAR_H],
            0,
            id="Framing/Request: a request split across reads",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, b"\r@    1!X\x02@ \n   1!H\r"],
            [BANNER, STAR_H],
            0,
            id="Framing/Request: CR on empty ignored, STX discards a partial request, LF ignored",
        ),
        # Writes (hazardous): before login a write gets +V; rows the panel would misparse are violations.
        pytest.param(ONE_AREA, True, [b"@    1!E00910001\r"], [PLUS_V], 0, id="Writes: pre-login write -> +V"),
        pytest.param(
            replace(ONE_AREA, login_required=False),
            True,
            [b"@    1!E00910001\r"],
            [b"\x02@     1+E\r\x00"],
            0,
            id="Writes [bench] open item 1: no login required, a pre-login write is served",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, b"@    1!P=X\x1e----\r", b"@    1!U" + b"X\x1e" * 7 + b"---\r", b"@    1!UX\r"],
            [BANNER, b"\x02@     1+P\r\x00", b"\x02@     1+U\r\x00", b"\x02@     1+U\r\x00"],
            9,
            id="Writes: misfit rows, more than 6 rows, missing tail -> violations",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [
                LOGIN,
                b"@    1!U101" + b"0" * 61 + b"N\x1e---\r",
                b"@    1!U000" + b"0" * 61 + b"N\x1e---\r",
                b"@    1!U097" + b"0" * 49 + b"017" + b"0" * 9 + b"N\x1e---\r",
            ],
            [BANNER, b"\x02@     1+U\r\x00", b"\x02@     1+U\r\x00", b"\x02@     1+U\r\x00"],
            3,
            id="Writes: profile above 100 or 000 (read as all-zero), private door above 16 (wireless) -> violation",
        ),
        # "?U" [F]: a profile with no area, no menu bit (0x40 aside) and no audit days is unpopulated; !U stores it
        # with menu byte 3 = 0x40 and no schedules, and ?U skips it (the output group does not count). A schedule
        # cell of 00 is stored as none (cell 2 here, so the packed read-back holds whether or not positions matter).
        pytest.param(
            ONE_AREA,
            True,
            [
                LOGIN,
                b"@    1!U099"
                + b"0" * 16
                + b"005"
                + b"0" * 8
                + b"01"
                + b"-" * 14
                + b"000000"
                + b"0" * 12
                + b"Z\x1e---\r",
                b"@    1?U099\r",
                b"@    1!U098" + b"0" * 27 + b"0100" + b"-" * 12 + b"000030" + b"0" * 12 + b"A\x1e---\r",
                b"@    1?U098\r",
            ],
            [
                BANNER,
                b"\x02@     1+U\r\x00",
                b"\x02@     1*U----\r\x00",
                b"\x02@     1+U\r\x00",
                b"\x02@     1*U098" + b"0" * 27 + b"01" + b"-" * 14 + b"000030" + b"0" * 12 + b"A\x1e----\r\x00",
            ],
            0,
            id="?U/Writes [F]: an unpopulated profile is stored cleared and skipped; a 00 schedule is none",
        ),
        pytest.param(
            ONE_AREA,
            True,
            [LOGIN, b"@    1!E00910000\r", b"@    1!E009X\r"],
            [BANNER, b"\x02@     1+E\r\x00", b"\x02@     1+E\r\x00"],
            2,
            id="Do not send > !E009: user 0000 or no 4 user digits -> violation (v213's handler emits only +E)",
        ),
        pytest.param(
            replace(ONE_AREA, firmware=214),
            True,
            [LOGIN, b"@    1? \r"],
            [BANNER, b"\x02@     1* 214 X15012/17/21213 \r\x00"],
            0,
            id="Version ?: the data version (213 in the v213 sample) is its own field, not the firmware level",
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
    assert await raw_exchange(fake, steps) == expected
    sent = b"".join(step for step in steps if isinstance(step, bytes))
    # Framing/Request: a frame ends at CR; STX discards a partial frame; LF and CR on an empty buffer are ignored.
    parts = (part.replace(b"\n", b"").rpartition(b"\x02")[2] for part in sent.split(b"\r")[:-1])
    assert fake.requests == tuple(part + b"\r" for part in parts if part)
    assert len(fake.take_violations()) == violations


def test_fake_start_timeout_stops_its_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    # A server that never comes up is reported as such, and its thread does not outlive start().
    async def never(*args: object, **kwargs: object) -> None:
        del args, kwargs
        await asyncio.sleep(10)

    monkeypatch.setattr("pydmp.testing.server._CONTROL_TIMEOUT", 0.2)
    monkeypatch.setattr("asyncio.start_server", never)
    with pytest.raises(RuntimeError, match="fake panel did not start"):
        FakePanel(ONE_AREA).start()
    assert not any(thread.name == "pydmp-fake-panel" for thread in threading.enumerate())


async def test_fake_restart_serves_a_clean_panel() -> None:
    # Context manager; stop() is idempotent; a restarted fake has forgotten hold() and unused scripts.
    fake = FakePanel(ONE_AREA)
    with fake:
        fake.hold()
        fake.script("!V2", "-VA")
    fake.stop()
    with fake:
        assert await raw_exchange(fake, [LOGIN]) == [BANNER]


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        pytest.param(nak("1", "VC"), b"\x02@     1-VC\r\x00", id="Framing/Reply: nak -VC, header @ SP AAAAA"),
        pytest.param(
            data("12345", "WQ", ["001OSIREN"], "---", nul=False),
            b"\x02@ 12345*WQ001OSIREN\x1e---\r",
            id="Outputs ?WQ: data rows end in 0x1E, fixed tail, NUL optional",
        ),
        pytest.param(
            s3_body("Za", 't "BU', 'z 003"FRONT DOOR', 'a 001"MAIN').encode("ascii"),
            REFERENCE_S3_BODY.encode("ascii"),
            id="Realtime events: reference example body, LLL 042 counts Z through CR",
        ),
        pytest.param(
            s3_body("Za", 't "BU', 'z 003"FRONT DOOR', 'a 001"MAIN', pad_names=True).encode("ascii"),
            b'Za\\060\\t "BU\\z 003"FRONT DOOR      \\a 001"MAIN            \\',
            id="Realtime events: names padded to 16, the type code not; LLL 060 = 042 + 6 + 12",
        ),
        pytest.param(
            s3_frame(REFERENCE_S3_BODY, account="    1", minutes_ago=0),
            REFERENCE_S3_FRAME,
            id="Realtime events: STX CRC4 SP SP acct5 SP &min5 body CR, CRC over the rest of the line",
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
        pytest.param(
            lambda: Scenario(firmware=102, users=(replace(TEST_USER, code="12345678901"),)),
            "at most 10 and 6",
            id="?P=<NNNN> layout: a 10-digit code below firmware 103",
        ),
        pytest.param(
            lambda: Scenario(users=(replace(TEST_USER, code="12F"),)),
            "fill digit F",
            id="?P=<NNNN> obfuscation: unused code and PIN digits are F, so a value cannot end in F",
        ),
        pytest.param(
            lambda: Scenario(profiles=(replace(DEFAULT_PROFILES[0], access_areas=(33,)),)),
            "areas must be 1-32",
            id="?U<NNN>: masks hold areas 1-32",
        ),
        pytest.param(
            lambda: Scenario(profiles=(replace(DEFAULT_PROFILES[0], menu_options=(256, 0, 0, 0)),)),
            "2 hex digits",
            id="?U<NNN>: menu options 2 hex each",
        ),
        pytest.param(
            lambda: Scenario(profiles=(replace(DEFAULT_PROFILES[0], schedules=(100,)),)),
            "at most 8 schedules",
            id="?U<NNN>: schedules 1-8, 2 digits each",
        ),
        pytest.param(
            lambda: Scenario(profiles=(replace(DEFAULT_PROFILES[0], private_doors=(1, 2, 3, 4, 5)),)),
            "3 digits",
            id="?U<NNN>: private doors 1-4, 3 digits each",
        ),
        pytest.param(
            lambda: Scenario(data_version=1000), "data_version must be 0-999", id="Version ?: data version(3)"
        ),
        pytest.param(
            lambda: Scenario(system="N--N-NN-NN-N-N"), "always -", id="System status ?WS: other positions are always -"
        ),
        pytest.param(lambda: s3_body("Za", "z " + "1" * 989), "LLL", id="Realtime events: LLL is 3 digits"),
        pytest.param(lambda: s3_body("Za", "z " + "1" * 988), None, id="Realtime events: LLL 999 fits"),
        pytest.param(lambda: s3_frame("", minutes_ago=100_000), "min5", id="Realtime events: min5 is 5 digits"),
        pytest.param(lambda: s3_frame("", minutes_ago=-1), "min5", id="Realtime events: min5 is not negative"),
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
    *,
    bench: bool,
    marked: bool,
    environ: dict[str, str],
    expected: PanelTarget | type[BaseException] | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if isinstance(expected, type):
        with pytest.raises(expected):
            select_bench_target(bench=bench, marked=marked, environ=environ, monkeypatch=monkeypatch)
        return
    assert select_bench_target(bench=bench, marked=marked, environ=environ, monkeypatch=monkeypatch) == expected
