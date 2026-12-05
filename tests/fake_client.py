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
