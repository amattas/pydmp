"""Bench-panel opt-in: which panel a ``panel_target`` test talks to.

The real XR150 is used only when pytest runs with ``--bench``, the test carries ``@pytest.mark.bench``
and ``PYDMP_BENCH_HOST``, ``PYDMP_BENCH_ACCOUNT`` and ``PYDMP_BENCH_KEY`` are set (the key injected by
``op run``, never stored in a file). Every other case gets the fake panel, so an exported environment
alone never drives the real panel.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pydmp.testing import FakePanel

BENCH_ENV = ("PYDMP_BENCH_HOST", "PYDMP_BENCH_ACCOUNT", "PYDMP_BENCH_KEY")
_ALLOW_HAZARDOUS = "PYDMP_BENCH_ALLOW_HAZARDOUS"
_HAZARDOUS_SKIP = "hazardous bench test: set PYDMP_BENCH_ALLOW_HAZARDOUS=1 to write to the bench panel"


@dataclass(frozen=True)
class PanelTarget:
    """The panel a test talks to: the bench XR150 (``fake`` is ``None``) or a started fake."""

    host: str
    port: int
    account: str
    key: str = field(repr=False)
    fake: FakePanel | None = None


def select_bench_target(
    *,
    bench: bool,
    marked: bool,
    environ: Mapping[str, str],
    monkeypatch: pytest.MonkeyPatch,
    hazardous: bool = False,
) -> PanelTarget | None:
    """Return the real bench target, or ``None`` when the test must use the fake.

    A ``hazardous`` test (``@pytest.mark.bench(hazardous=True)``: it writes to the panel) also needs
    ``PYDMP_BENCH_ALLOW_HAZARDOUS=1``; without it the test is skipped before any panel is built. The marker is
    only the early skip: whenever the bench target is returned, a guard is installed on ``monkeypatch`` that also
    skips the test as soon as it builds a hazardous panel or session (unless consented), so no caller can pick
    the bench panel without it.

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
    if hazardous and environ.get(_ALLOW_HAZARDOUS) != "1":
        pytest.skip(_HAZARDOUS_SKIP)
    _guard_hazardous_panels(monkeypatch, environ)
    return PanelTarget(
        environ["PYDMP_BENCH_HOST"],
        int(environ.get("PYDMP_BENCH_PORT", "2011")),
        environ["PYDMP_BENCH_ACCOUNT"],
        environ["PYDMP_BENCH_KEY"],
    )


def _guard_hazardous_panels(monkeypatch: pytest.MonkeyPatch, environ: Mapping[str, str]) -> None:
    """Skip the test as soon as it builds an ``allow_hazardous`` panel or session, unless consented.

    Installed by :func:`select_bench_target` whenever it picks the bench panel: the guard keys on what the test
    builds, not on how it is marked, so a test that forgets ``bench(hazardous=True)`` still cannot write to the
    bench panel without ``PYDMP_BENCH_ALLOW_HAZARDOUS=1``.
    """
    if environ.get(_ALLOW_HAZARDOUS) == "1":
        return
    from pydmp.panel.core import _PanelCore
    from pydmp.session.session import Session

    for cls in (_PanelCore, Session):
        monkeypatch.setattr(cls, "__init__", _refusing_hazardous(cls.__init__))


def _refusing_hazardous(init: Callable[..., None]) -> Callable[..., None]:
    @functools.wraps(init)
    def guarded(self: object, *args: object, **kwargs: object) -> None:
        if kwargs.get("allow_hazardous") is True:
            pytest.skip(_HAZARDOUS_SKIP)
        init(self, *args, **kwargs)

    return guarded
