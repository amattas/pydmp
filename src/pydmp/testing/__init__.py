"""Protocol-accurate fake DMP panel for tests (public).

Semver-stable: the names in ``__all__``, ``frames.reply``/``nak``/``data``, ``crc.crc16_arc`` and
``s3.s3_body``/``s3_frame``; every other name in this package is an implementation detail.

``S3Client`` plays the panel's side of a Serial 3 connection against a ``DMPStatusServer``: frames
built with ``s3.s3_frame`` (this package's own CRC-16/ARC) go out, the listener's ACK/NAK replies come
back.

``FakeSddpPanel`` plays a panel's SDDP discovery side on a loopback UDP socket (``testing.sddp``).

``FakePanel`` serves a :class:`Scenario` on a loopback socket from its own thread, applying the session
rules and paging of docs/protocol.md, and records every request and every protocol violation
(pipelined requests, ``?WA``/``?WX`` inside a ``?WB`` scan). It is an independent oracle: this package
imports nothing from pydmp's own framing, so a library bug and a fake bug cannot cancel out.

Interpretations where the reference is silent or unconfirmed (all flagged **[bench]** in the
reference or here):

- Whether port 2011 requires login is panel configuration (open item 1): ``Scenario.login_required``.
- The trailing NUL after each reply is optional (open item 1): ``FakePanel(nul=...)``.
- The idle-expiry unsolicited ``+V`` and ``-VB`` on a second ``!V2`` are unconfirmed (open item 2):
  ``FakePanel.expire_session()``; after an implicit login (``login_required=False``) a second ``!V2``
  answers ``+V0…`` instead of ``-VB``.
- A ``!V2`` key longer than 8 bytes is answered ``-VC``; the reference states only an 8-byte compare,
  so a real panel may ignore the extra bytes (unconfirmed).
- Two requests in one read: the reference gives no reply; the fake records a violation and answers one
  ``--``.
- ``!J`` answers ``+J`` for doors 01..device count and 17-96, else ``-JA``; ``!M`` answers ``+M`` for any
  keypad but ``00``; ``!D`` always answers ``+D`` and leaves the ``?EM`` clock unchanged. These replies and
  the ``!D`` + ``?EM`` round trip are unconfirmed (open item 6 **[bench]**).

Not modelled yet: every command except ``!V2``, ``!V0``, ``!H``, ``? ``, ``?ZX1``, ``?WA``, ``?WB``, ``?WQ``, ``?WS``,
``?WX``, ``!Q``, ``!J``, ``!M``, ``?EMS0000000001`` (the clock read), ``!D``, ``?P=`` and ``?U`` answers the generic
reject ``--``, where a real panel answers it (use ``FakePanel.script`` for those); that includes every other
``?EM`` argument (event windows) and ``?EI``. ``?P=`` and ``?U`` pages hold at most 2 rows (the page budget's
practical result), and profile 000 is listed only when the scenario has it.

Example:
    >>> with FakePanel(Scenario(key="ABCD1234")) as fake:  # doctest: +SKIP
    ...     panel = DMPPanel(port=fake.port)
"""

from .s3 import S3Client
from .scenario import FakeArea, FakeOutput, FakeZone, Scenario
from .sddp import FakeSddpPanel
from .server import FakePanel

__all__ = ["FakeArea", "FakeOutput", "FakePanel", "FakeSddpPanel", "FakeZone", "S3Client", "Scenario"]
