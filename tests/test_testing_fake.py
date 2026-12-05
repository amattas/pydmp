"""Self-tests of the pydmp.testing fake panel against literal docs/protocol.md bytes.

Expected replies are byte literals from the reference, never produced by the fake's own helpers, so a
framing bug in the fake cannot hide behind itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence

import pytest

from pydmp.testing import FakeArea, FakePanel, Scenario
from pydmp.testing.crc import crc16_arc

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


async def _raw_exchange(fake: FakePanel, steps: Sequence[bytes | str]) -> list[bytes]:
    """Write each bytes step in one write (or call the named control) and read what comes back."""
    reader, writer = await asyncio.open_connection(fake.host, fake.port)
    replies = []
    try:
        for step in steps:
            if isinstance(step, bytes):
                writer.write(step)
                await writer.drain()
            else:
                getattr(fake, step)()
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
            Scenario(areas=(FakeArea(1, "MAIN"),), login_required=False),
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
            Scenario(areas=(FakeArea(1, "MAIN"),), login_allowed=False),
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
            id="Login !V2: second !V2 on a logged-in session -VB",
        ),
        pytest.param(
            Scenario(areas=(FakeArea(1, "MAIN"),), busy=True),
            True,
            [LOGIN],
            [b"\x02@     1-VB\r\x00"],
            0,
            id="Login !V2: busy -VB",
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
        pytest.param(
            ONE_AREA,
            True,
            [b"@00001!V2ABCD1234\r"],
            [BANNER],
            0,
            id="Framing/Request: a space reads as 0",
        ),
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
            [LOGIN, "expire_session", H],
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
    ],
)
async def test_fake_session_rules(
    make_fake_panel: MakeFake,
    *,
    scenario: Scenario,
    nul: bool,
    steps: list[bytes | str],
    expected: list[bytes],
    violations: int,
) -> None:
    fake = make_fake_panel(scenario, nul=nul)
    assert await _raw_exchange(fake, steps) == expected
    sent = b"".join(step for step in steps if isinstance(step, bytes))
    assert fake.requests == tuple(part + b"\r" for part in sent.split(b"\r")[:-1])
    assert len(fake.take_violations()) == violations


@pytest.mark.parametrize(
    ("data", "crc"),
    [
        pytest.param(b"123456789", 0xBB3D, id="CRC-16/ARC catalogue check value"),
        pytest.param(b"", 0x0000, id="empty input is the initial value"),
    ],
)
def test_crc16_arc_known_answer(data: bytes, crc: int) -> None:
    assert crc16_arc(data) == crc
