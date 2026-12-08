"""Raw-socket client and literal docs/protocol.md frames for the pydmp.testing self-tests.

Expected replies are byte literals from the reference, never produced by the fake's own helpers, so a
framing bug in the fake cannot hide behind itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence

from pydmp.testing import FakePanel

MakeFake = Callable[..., FakePanel]
Step = bytes | Callable[[FakePanel], object]

LOGIN = b"@    1!V2ABCD1234\r"
H = b"@    1!H\r"
BANNER = b"\x02@     1+V020000100001\r\x00"
PLUS_V = b"\x02@     1+V\r\x00"
STAR_H = b"\x02@     1*H\r\x00"
SILENCE = b""
_SILENCE_WAIT = 0.2

REFERENCE_S3_BODY = 'Za\\042\\t "BU\\z 003"FRONT DOOR\\a 001"MAIN\\'
"""The docs/protocol.md "Realtime events" example body (41 characters; with CR, ``LLL`` = 042)."""
REFERENCE_S3_FRAME = b'\x02F14D      1 &00000Za\\042\\t "BU\\z 003"FRONT DOOR\\a 001"MAIN\\\r'
"""That body in a full PC Log frame: account ``    1``, ``&00000``.

The CRC ``F14D`` was computed by hand with ``testing.crc.crc16_arc`` (pinned by the catalogue check value)
over the bytes after the CRC field: from the first ``SP`` after ``CRC4`` through the final ``\\``, CR
excluded ("CRC-16/ARC … over the rest of the line after the CRC field"). It was never produced by
``s3_frame``, so the builder and ``events.frame`` cannot share a misreading of the span.
"""


async def read_reply(reader: asyncio.StreamReader) -> bytes:
    """Read one frame (to CR plus a NUL if one follows), or ``SILENCE`` when none arrives."""
    try:
        frame = await asyncio.wait_for(reader.readuntil(b"\r"), _SILENCE_WAIT)
    except TimeoutError:
        return SILENCE
    try:
        return frame + await asyncio.wait_for(reader.readexactly(1), 0.05)
    except TimeoutError:
        return frame


async def raw_exchange(fake: FakePanel, steps: Sequence[Step]) -> list[bytes]:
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
            replies.append(await read_reply(reader))
    finally:
        writer.close()
        await writer.wait_closed()
    return replies
