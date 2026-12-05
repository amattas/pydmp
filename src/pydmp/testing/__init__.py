"""Protocol-accurate fake DMP panel for tests (public, semver-stable).

``FakePanel`` serves a :class:`Scenario` on a loopback socket from its own thread, applying the session
rules and paging of docs/protocol.md, and records every request and every protocol violation
(pipelined requests, ``?WA``/``?WX`` inside a ``?WB`` scan). It is an independent oracle: this package
imports nothing from pydmp's own framing, so a library bug and a fake bug cannot cancel out.

Interpretations where the reference is silent or unconfirmed (all flagged **[bench]** in the
reference or here):

- Whether port 2011 requires login is panel configuration: ``Scenario.login_required``.
- The trailing NUL after each reply is optional: ``FakePanel(nul=...)``.

Example:
    >>> with FakePanel(Scenario(key="ABCD1234")) as fake:  # doctest: +SKIP
    ...     panel = DMPPanel(port=fake.port)
"""

from .scenario import FakeArea, FakeOutput, FakeZone, Scenario
from .server import FakePanel

__all__ = ["FakeArea", "FakeOutput", "FakePanel", "FakeZone", "Scenario"]
