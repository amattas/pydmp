"""Pytest fixtures and compatibility re-exports for shared test scaffolding."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from .bench import PanelTarget, select_bench_target
from .fakes import FakeWriter, ManualClock, MinimalPanel, make_user_code

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator
    from pathlib import Path

    from pydmp import DMPPanel
    from pydmp.testing import FakePanel, FakeSddpPanel, Scenario

__all__ = ["FakeWriter", "ManualClock", "MinimalPanel", "make_user_code"]


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register ``--bench``: point ``@pytest.mark.bench`` tests at the XR150 named by ``PYDMP_BENCH_*``."""
    parser.addoption(
        "--bench",
        action="store_true",
        default=False,
        help="run @pytest.mark.bench tests that request panel_target against the PYDMP_BENCH_* panel",
    )


@pytest.fixture
def cli_cfg(tmp_path: Path) -> Callable[..., Path]:
    """Factory fixture for writing a CLI config YAML file.

    Replaces the ``_cfg(tmp_path)`` / ``_cfg_top(tmp_path)`` helpers duplicated across
    CLI test files. Call with ``top_level=True`` for the unnested ("not under 'panel'")
    config shape used to exercise config normalization.
    """

    def _make(*, top_level: bool = False, host: str = "h", port: int = 2011, timeout: float = 1) -> Path:
        p = tmp_path / "cfg.yaml"
        if top_level:
            p.write_text(f"host: {host}\naccount: '1'\nremote_key: 'K'\nport: {port}\ntimeout: {timeout}\n")
        else:
            p.write_text(
                f"panel:\n  host: {host}\n  account: '1'\n  remote_key: 'K'\n  port: {port}\n  timeout: {timeout}\n"
            )
        return p

    return _make


@pytest.fixture
def cli_panel(monkeypatch: pytest.MonkeyPatch) -> Callable[[type[object]], None]:
    """Set the panel class the CLI constructs; the one patch point for every CLI test."""
    import pydmp.cli._runner

    def _install(panel_cls: type[object]) -> None:
        monkeypatch.setattr(pydmp.cli._runner, "DMPPanel", panel_cls)

    return _install


@pytest.fixture
def make_fake_panel() -> Iterator[Callable[..., FakePanel]]:
    """Factory for started :class:`pydmp.testing.FakePanel` instances.

    Every fake is stopped at teardown, and none may have recorded a protocol violation (pipelined
    requests, ``?WA``/``?WX`` inside a ``?WB`` scan): a test that provokes one must take it.
    """
    from pydmp.testing import FakePanel

    started: list[FakePanel] = []

    def _make(scenario: Scenario | None = None, *, nul: bool = True) -> FakePanel:
        fake = FakePanel(scenario, nul=nul)
        fake.start()
        started.append(fake)
        return fake

    yield _make
    for fake in started:
        fake.stop()
    assert [fake.take_violations() for fake in started] == [() for _ in started]


def _fake_from_param(request: pytest.FixtureRequest, make_fake_panel: Callable[..., FakePanel]) -> FakePanel:
    param = getattr(request, "param", None)
    if isinstance(param, dict):
        return make_fake_panel(nul=param["nul"])
    return make_fake_panel(param)


@pytest.fixture
def fake_panel(request: pytest.FixtureRequest, make_fake_panel: Callable[..., FakePanel]) -> FakePanel:
    """One started fake panel; indirect param: a ``Scenario`` or ``{"nul": bool}``."""
    return _fake_from_param(request, make_fake_panel)


@pytest.fixture
async def connected_panel(fake_panel: FakePanel, rate_limit_off: None) -> AsyncIterator[DMPPanel]:
    """A ``DMPPanel`` logged in to ``fake_panel`` (unpaced); disconnected at teardown."""
    from pydmp import DMPPanel

    del rate_limit_off
    panel = DMPPanel(port=fake_panel.port, timeout=2.0)
    await panel.connect(fake_panel.host, fake_panel.scenario.account, fake_panel.scenario.key)
    yield panel
    await panel.disconnect()


@pytest.fixture
def rate_limit_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disable send-to-send pacing for transports built during the test (the fake needs none)."""
    import pydmp.session.transport

    monkeypatch.setattr(pydmp.session.transport, "RATE_LIMIT_SECONDS", 0)


@pytest.fixture
def panel_target(request: pytest.FixtureRequest, make_fake_panel: Callable[..., FakePanel]) -> PanelTarget:
    """The bench XR150 under ``--bench`` for ``bench``-marked tests (see ``tests/bench.py``), else a fake.

    Indirect param (fake only): a ``Scenario`` or ``{"nul": bool}``. The fake runs without pacing. A test marked
    ``bench(hazardous=True)`` is skipped on the bench panel unless ``PYDMP_BENCH_ALLOW_HAZARDOUS=1``, and so is
    any test that builds an ``allow_hazardous`` panel or session against it (``select_bench_target``
    installs that guard on this test's ``monkeypatch``).
    """
    marker = request.node.get_closest_marker("bench")
    real = select_bench_target(
        bench=bool(request.config.getoption("--bench")),
        marked=marker is not None,
        environ=os.environ,
        hazardous=marker is not None and bool(marker.kwargs.get("hazardous")),
        monkeypatch=request.getfixturevalue("monkeypatch"),
    )
    if real is not None:
        return real
    request.getfixturevalue("rate_limit_off")
    fake = _fake_from_param(request, make_fake_panel)
    return PanelTarget(fake.host, fake.port, fake.scenario.account, fake.scenario.key, fake)


@pytest.fixture
def fake_sddp() -> Iterator[FakeSddpPanel]:
    """A started loopback :class:`pydmp.testing.FakeSddpPanel` (MAC ``000b9402c5a9``); closed at teardown."""
    from pydmp.testing import FakeSddpPanel

    with FakeSddpPanel(mac="000b9402c5a9") as fake:
        yield fake


@pytest.fixture(autouse=True)
def _release_panel_guard() -> Iterator[None]:
    """Forget every one-connection-per-panel registration after each test (a failed test may leak one)."""
    yield
    from pydmp.panel.core import _PanelCore

    with _PanelCore._active_lock:
        _PanelCore._active.clear()
