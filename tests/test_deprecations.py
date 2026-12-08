"""Every deprecated member warns once, at the caller's line, naming the replacement the migration guide lists.

Rows are enumerated, never hand-listed: every member ``iter_deprecated(pydmp)`` finds, plus every first-column
entry of the migration guide's "Deprecated in 2.0, removed in 3.0" table (so a table row whose member is not
decorated fails too).
"""

from __future__ import annotations

import inspect
import re
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

import pytest

import pydmp
from pydmp import AreaSync, DMPPanel, DMPPanelSync, DMPStatusServer, OutputSync, ZoneSync
from pydmp._compat import Deprecation, iter_deprecated

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Iterator

    from pydmp.sync._legacy import _EntityShim
    from pydmp.testing import FakePanel

MIGRATION: Final = Path(__file__).resolve().parents[1] / "docs" / "guide" / "migration.md"
SECTION: Final = "### Deprecated in 2.0, removed in 3.0"

# Owner class -> how to get a live instance from a connected facade (DMPPanel: the one it runs, whose
# coroutines are awaited on the facade's loop).
OWNERS: Final[dict[type, Callable[[DMPPanelSync], object]]] = {
    AreaSync: lambda panel: panel.get_area(1),
    ZoneSync: lambda panel: panel.get_zone(1),
    OutputSync: lambda panel: panel.get_outputs()[0],  # read, so toggle_sync() knows the state
    DMPPanel: lambda panel: panel._target,
    DMPPanelSync: lambda panel: panel,
    DMPStatusServer: lambda _: DMPStatusServer(port=0),
}
# Required parameter name -> the value a row passes.
SAMPLE_ARGS: Final[dict[str, object]] = {"mode": "S", "callback": print}
# Scripted replies for the commands the deprecated actions send (the fake does not model them).
REPLIES: Final = (("!C01", "+C"), ("!O01", "+O"), ("!X001", "+X"), ("!Y001", "+Y"), ("!Q001", "+Q"))
# Members whose replacement is not a drop-in: the warning itself must say what refresh() adds and how to keep
# the 1.x ?WA + ?WB scope (migration guide, item 5), not only name refresh().
_WQ_FAILS: Final = "also reads outputs, and a ?WQ failure fails it"
_SYNC_SCOPE: Final = (_WQ_FAILS, "no sync ?WA + ?WB re-read exists yet, so keep this call for that scope")
SCOPE_GUIDANCE: Final[dict[str, tuple[str, ...]]] = {
    "DMPPanel.update_status()": (_WQ_FAILS, "the 1.x scope is Area.get_state()"),
    "DMPPanelSync.update_status()": _SYNC_SCOPE,
    "AreaSync.get_state_sync()": _SYNC_SCOPE,
    "ZoneSync.get_state_sync()": _SYNC_SCOPE,
}


def _table() -> dict[str, str]:
    """First-cell member name -> second cell without backticks, from the migration guide's deprecation table."""
    section = MIGRATION.read_text(encoding="utf-8").partition(SECTION)[2].partition("\n#")[0]
    rows = {}
    for line in section.splitlines():
        if match := re.match(r"\|\s*`([^`]+)`[^|]*\|([^|]*)\|", line):
            rows[match[1]] = match[2].replace("`", "").strip()
    return rows


def _display_names() -> Iterator[str]:
    yield from (deprecation.display for _, deprecation in iter_deprecated(pydmp))
    yield from _table()


def _resolve(display: str) -> tuple[object, type]:
    """The member a display name (``AreaSync.arm_sync()`` or ``AreaSync``) denotes, and its owner class."""
    owner_name, _, member = display.removesuffix("()").partition(".")
    owner = getattr(pydmp, owner_name)
    return (vars(owner)[member] if member else owner), owner


async def _await(call: Coroutine[object, object, object]) -> None:
    """Await a deprecated coroutine here, so its warning names this file."""
    await call


def _call(member: object, owner: type, instance: object, legacy: DMPPanelSync) -> None:
    """Call the deprecated member once, here (the warning must name this file)."""
    if member is owner:
        owner(cast("_EntityShim", instance)._target, legacy)
        return
    name = getattr(member, "__name__", "")
    bound = getattr(instance, name)
    required = [p.name for p in inspect.signature(bound).parameters.values() if p.default is p.empty]
    result = bound(**{param: SAMPLE_ARGS[param] for param in required})
    if inspect.iscoroutine(result):
        legacy._runner.run(_await(result))


@pytest.fixture
def legacy(fake_panel: FakePanel, rate_limit_off: None) -> Iterator[DMPPanelSync]:
    del rate_limit_off
    for prefix, reply in REPLIES:
        fake_panel.script(prefix, reply)
    panel = DMPPanelSync(port=fake_panel.port, timeout=2.0)
    panel.connect(fake_panel.host, fake_panel.scenario.account, fake_panel.scenario.key)
    yield panel
    panel.disconnect()
    panel.close()


@pytest.mark.parametrize("display", sorted(set(_display_names())))
def test_deprecated_members_warn(legacy: DMPPanelSync, display: str) -> None:
    member, owner = _resolve(display)
    deprecation = vars(member).get("__pydmp_deprecated__")
    assert isinstance(deprecation, Deprecation), f"{display}: listed in the migration guide but not deprecated"
    assert owner in OWNERS, f"{display}: add an OWNERS entry for {owner.__name__}"
    instance = OWNERS[owner](legacy)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _call(member, owner, instance, legacy)
    found = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert [(str(w.message), w.filename) for w in found] == [(deprecation.message, __file__)]
    missing = [phrase for phrase in SCOPE_GUIDANCE.get(display, ()) if phrase not in deprecation.message]
    assert not missing, f"{display}: the warning no longer says what to keep or use: {missing}"
    assert deprecation.replacement in _table().get(deprecation.display, ""), "migration table row missing or drifted"
    if member is owner:
        undecorated = [
            name
            for name, value in vars(owner).items()
            if not name.startswith("_") and callable(value) and "__pydmp_deprecated__" not in vars(value)
        ]
        assert not undecorated, f"public method without a deprecation: {undecorated}"
