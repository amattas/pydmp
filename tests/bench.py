"""Bench-panel opt-in: which panel a ``panel_target`` test talks to.

The real XR150 is used only when pytest runs with ``--bench``, the test carries ``@pytest.mark.bench``
and ``PYDMP_BENCH_HOST``, ``PYDMP_BENCH_ACCOUNT`` and ``PYDMP_BENCH_KEY`` are set (the key injected by
``op run``, never stored in a file). Every other case gets the fake panel, so an exported environment
alone never drives the real panel.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydmp.testing import FakePanel

BENCH_ENV = ("PYDMP_BENCH_HOST", "PYDMP_BENCH_ACCOUNT", "PYDMP_BENCH_KEY")


@dataclass(frozen=True)
class PanelTarget:
    """The panel a test talks to: the bench XR150 (``fake`` is ``None``) or a started fake."""

    host: str
    port: int
    account: str
    key: str = field(repr=False)
    fake: FakePanel | None = None


def select_bench_target(
    *, bench: bool, marked: bool, environ: Mapping[str, str], hazardous: bool = False
) -> PanelTarget | None:
    """Return the real bench target, or ``None`` when the test must use the fake.

    A ``hazardous`` test (``@pytest.mark.bench(hazardous=True)``: it writes to the panel) also needs
    ``PYDMP_BENCH_ALLOW_HAZARDOUS=1``; without it the test is skipped before any panel is built.

    Raises:
        pytest.fail.Exception: ``--bench`` and the requesting test is not marked ``bench``.
        pytest.UsageError: ``--bench`` without the full ``PYDMP_BENCH_*`` environment.
        pytest.skip.Exception: ``--bench``, a hazardous test and ``PYDMP_BENCH_ALLOW_HAZARDOUS`` not ``1``.
    """
    if not bench:
        return None
    if not marked:
        pytest.fail("--bench: only @pytest.mark.bench tests may request panel_target")
    missing = [name for name in BENCH_ENV if not environ.get(name)]
    if missing:
        raise pytest.UsageError(f"--bench needs {', '.join(missing)} (run under op run)")
    if hazardous and environ.get("PYDMP_BENCH_ALLOW_HAZARDOUS") != "1":
        pytest.skip("hazardous bench test: set PYDMP_BENCH_ALLOW_HAZARDOUS=1 to write to the bench panel")
    return PanelTarget(
        environ["PYDMP_BENCH_HOST"],
        int(environ.get("PYDMP_BENCH_PORT", "2011")),
        environ["PYDMP_BENCH_ACCOUNT"],
        environ["PYDMP_BENCH_KEY"],
    )


def guard_hazardous_panels(monkeypatch: pytest.MonkeyPatch, environ: Mapping[str, str]) -> None:
    """Stub (red run only)."""
    del monkeypatch, environ
