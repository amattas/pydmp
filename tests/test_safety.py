"""Safety tiers (D3, D3a): the hazardous opt-in gate on every surface.

A test-only hazardous spec, ``test_probe``, sends the harmless System status query ``?WS`` (docs/protocol.md
"System status ``?WS``"), so "allowed" proves bytes reach the fake without a dangerous body.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final, Protocol, cast

import pytest

from pydmp import DMPPanel, DMPPanelSync
from pydmp.exceptions import DMPHazardousDisabledError
from pydmp.safety import hazardous
from pydmp.sync._adapter import _sync
from pydmp.wire import registry
from pydmp.wire.replies import Data
from pydmp.wire.spec import CommandSpec, Tier

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from pydmp.testing import FakePanel

SPEC: Final = CommandSpec(
    name="test_probe",
    template="?WS",
    tier=Tier.HAZARDOUS,
    expects=frozenset({Data}),
    reply_codes=frozenset({"WS"}),
)


async def _probe(self: DMPPanel) -> Data:
    """Send the probe through the panel's session (a hazardous member as PR 17 and PR 24 write them)."""
    return await self._require_session().expect_data(SPEC.build())


class _Probed(Protocol):
    def probe(self) -> Coroutine[object, object, Data]: ...


class _ProbedSync(Protocol):
    def probe(self) -> Data: ...


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register ``SPEC`` and attach ``probe`` to ``DMPPanel`` and ``DMPPanelSync`` for one test."""
    monkeypatch.setattr(registry, "ALL_SPECS", (*registry.ALL_SPECS, SPEC))
    member = hazardous(SPEC)(_probe)
    monkeypatch.setattr(DMPPanel, "probe", member, raising=False)
    monkeypatch.setattr(DMPPanelSync, "probe", _sync(member), raising=False)


def _probes(fake: FakePanel) -> int:
    return sum(frame.endswith(b"?WS\r") for frame in fake.requests)


async def _via_async(fake: FakePanel, *, allow: bool) -> str:
    panel = DMPPanel(port=fake.port, timeout=2.0, allow_hazardous=allow)
    await panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
    try:
        return (await cast("_Probed", panel).probe()).root
    finally:
        await panel.disconnect()


def _via_sync(fake: FakePanel, *, allow: bool) -> str:
    with DMPPanelSync(port=fake.port, timeout=2.0, allow_hazardous=allow) as panel:
        panel.connect(fake.host, fake.scenario.account, fake.scenario.key)
        return cast("_ProbedSync", panel).probe().root


_SURFACES: Final[dict[str, Callable[..., str | Coroutine[object, object, str]]]] = {
    "async": _via_async,
    "sync": _via_sync,
}


def _run(surface: str, fake: FakePanel, *, allow: bool) -> str:
    outcome = _SURFACES[surface](fake, allow=allow)
    return asyncio.run(outcome) if asyncio.iscoroutine(outcome) else outcome


_GATE_ROWS: Final = [
    *(
        pytest.param(surface, allow, id=f"probe-{surface}-{'on' if allow else 'off'}")
        for surface in _SURFACES
        for allow in (False, True)
    ),
    pytest.param("mis-tiered-spec-rejected-at-decoration", False, id="mis-tiered-spec-rejected-at-decoration"),
]


@pytest.mark.usefixtures("probe", "rate_limit_off")
@pytest.mark.parametrize(("surface", "allow"), _GATE_ROWS)
def test_hazardous_gate(fake_panel: FakePanel, surface: str, *, allow: bool) -> None:
    # D3: a hazardous command needs the explicit opt-in on every surface; refused means nothing was sent.
    if surface == "mis-tiered-spec-rejected-at-decoration":
        with pytest.raises(TypeError, match="system_status"):
            hazardous(registry.SYSTEM_STATUS)
        return
    if allow:
        assert _run(surface, fake_panel, allow=True) == "WS"
        assert _probes(fake_panel) == 1
    else:
        with pytest.raises(DMPHazardousDisabledError, match=r"^test_probe is hazardous"):
            _run(surface, fake_panel, allow=False)
        assert _probes(fake_panel) == 0
