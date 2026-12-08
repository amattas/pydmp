r"""Event-history rows for the ``?EI`` tests and the fake (docs/protocol.md "Get time / event history").

SYNTHETIC, pending the B3 bench capture (open item 6 **[bench]**): each row is built from the reference
layout, 5-char space-padded account + `` /`` + 5-digit age in minutes + a Serial 3 frame with its CR stripped,
and each ``LLL`` counts ``Z`` through the stripped CR ("Realtime events": "length from ``Z`` through CR"; the
reference example ``Za\042\…`` is 41 characters before its CR). B3 replaces these with sanitised captured rows
(digits of the account and same-length names only) and confirms the offset; tests read the account from
:data:`ACCOUNT`, never a literal.
"""

from typing import Final

ACCOUNT: Final = "    1"
"""The rows' account field, exactly as the panel pads it (right-justified, spaces)."""

ALARM: Final = ACCOUNT + ' /00012Za\\042\\t "BU\\z 003"FRONT DOOR\\a 001"MAIN\\'
"""A burglary alarm on zone 3, 12 minutes ago."""
ARMED: Final = ACCOUNT + ' /00030Zq\\039\\t "CL\\a 001"MAIN\\u 00001"ADMIN\\'
"""Area 1 armed by user 1, 30 minutes ago."""
AGE_ZERO: Final = ACCOUNT + ' /00000Zx\\041\\t "BU\\z 005"BACK DOOR\\a 001"MAIN\\'
"""Zone 5 bypassed this minute (age ``00000``)."""
DOOR: Final = ACCOUNT + ' /00005Zj\\043\\t "DA\\v 001"FRONT DOOR\\u 00002"BOB\\'
"""Door 1 access granted to user 2, 5 minutes ago (door-access buffer)."""
OLD: Final = ACCOUNT + ' /00090Zq\\039\\t "OP\\a 001"MAIN\\u 00001"ADMIN\\'
"""Area 1 disarmed 90 minutes ago (outside a 60-minute window)."""
ESCAPED: Final = ACCOUNT + ' /00007Zr\\041\\t "BU\\z 004"MUD/ROOM\\a 001"BOB\'S\\'
r"""Zone 4 restored; its names carry ``/`` and ``'`` (the panel's escapes for ``\`` and ``"``)."""


def with_lll(row: str, lll: str) -> str:
    """``row`` with its 3-character ``LLL`` field replaced (a malformed length)."""
    return row[:15] + lll + row[18:]
