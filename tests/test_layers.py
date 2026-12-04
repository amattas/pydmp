"""Layer import gate (spec §9.3).

Every module of ``src/pydmp`` except the ``pydmp`` facade is classified into a layer row by its longest
dotted-prefix match, and every ``pydmp`` import it makes (absolute or relative, lazy or under
``TYPE_CHECKING``) must resolve to a module the row allows. Modules that predate the layering are listed
in ``LEGACY_MODULES`` and removed before classification; the map may only shrink, so the
``unclassified`` row fails on a key naming a missing module or a module that would pass its row.
"""

import ast
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Final

import pytest

SRC: Final = Path(__file__).resolve().parents[1] / "src"
FACADE: Final = "pydmp"


@dataclass(frozen=True)
class Layer:
    """One row of the spec §9.3 layer table."""

    name: str
    members: tuple[str, ...]
    allowed: tuple[str, ...]

    def allows(self, target: str) -> bool:
        return any(_under(target, prefix) for prefix in self.allowed)


_DATA: Final = (
    "pydmp.model",
    "pydmp.const",
    "pydmp.exceptions",
    "pydmp._log",
    "pydmp._compat",
)
_PURE: Final = (
    "pydmp.wire",
    "pydmp.crypto",
    "pydmp.events.frame",
    "pydmp.events.parser",
    "pydmp.events.model",
    "pydmp.discovery.sddp",
    "pydmp.safety",
)
_SESSION: Final = ("pydmp.session",)
_ORCHESTRATION: Final = (
    "pydmp.entities",
    "pydmp.panel",
    "pydmp.events.server",
    "pydmp.events.apply",
    "pydmp.discovery.scanner",
)
_SYNC: Final = ("pydmp.sync",)
_FRONT: Final = ("pydmp.cli", "pydmp.mqtt")
_TESTING: Final = ("pydmp.testing",)

LAYERS: Final[tuple[Layer, ...]] = (
    Layer("data", _DATA, _DATA),
    Layer("pure", _PURE, _DATA + _PURE),
    Layer("session", _SESSION, _DATA + _PURE + _SESSION),
    Layer("orchestration", _ORCHESTRATION, _DATA + _PURE + _SESSION + _ORCHESTRATION),
    Layer("sync", _SYNC, _DATA + _PURE + _SESSION + _ORCHESTRATION + _SYNC),
    Layer(
        "front",
        _FRONT,
        (
            FACADE,
            "pydmp.exceptions",
            "pydmp.model",
            "pydmp.safety",
            "pydmp.const",
            *_FRONT,
        ),
    ),
    Layer("testing", _TESTING, ("pydmp.model", "pydmp.const", *_TESTING)),
)

# Exact module name -> number of the PR that rewrites it into a layer row. Shrink-only.
LEGACY_MODULES: Final[dict[str, int]] = {
    "pydmp.area": 5,
    "pydmp.cli._runner": 5,
    "pydmp.cli.control": 5,
    "pydmp.cli.events": 5,
    "pydmp.cli.status": 5,
    "pydmp.cli.users": 5,
    "pydmp.output": 5,
    "pydmp.panel": 5,
    "pydmp.panel_sync": 6,
    "pydmp.profile": 12,
    "pydmp.protocol": 5,
    "pydmp.status_parser": 10,
    "pydmp.status_server": 10,
    "pydmp.transport": 5,
    "pydmp.transport_sync": 6,
    "pydmp.user": 12,
    "pydmp.zone": 5,
}


def _under(module: str, prefix: str) -> bool:
    """Return whether ``module`` is ``prefix`` or inside it; the facade matches only itself."""
    return module == prefix or (prefix != FACADE and module.startswith(prefix + "."))


@cache
def _sources() -> dict[str, Path]:
    modules = {}
    for path in sorted((SRC / FACADE).rglob("*.py")):
        if "__pycache__" not in path.parts:
            parts = path.relative_to(SRC).with_suffix("").parts
            modules[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return modules


def _classify(module: str) -> Layer | None:
    matches = [(len(prefix), layer) for layer in LAYERS for prefix in layer.members if _under(module, prefix)]
    return max(matches, key=lambda match: match[0])[1] if matches else None


def _imports(module: str) -> set[str]:
    """Resolve every ``pydmp`` import of ``module`` to the module it names."""
    path = _sources()[module]
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    targets = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            targets |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package.rsplit(".", node.level - 1)[0]
                base = f"{anchor}.{base}" if base else anchor
            for alias in node.names:
                submodule = f"{base}.{alias.name}"
                targets.add(submodule if submodule in _sources() else base)
    return {target for target in targets if target == FACADE or target.startswith(FACADE + ".")}


def _violations(module: str, layer: Layer) -> list[str]:
    return sorted(target for target in _imports(module) if not layer.allows(target))


def _layered() -> dict[str, Layer | None]:
    return {module: _classify(module) for module in _sources() if module != FACADE and module not in LEGACY_MODULES}


@pytest.mark.parametrize(
    "layer",
    [
        *(pytest.param(row, id=row.name) for row in LAYERS),
        pytest.param(None, id="unclassified"),
    ],
)
def test_layers(layer: Layer | None) -> None:
    if layer is None:
        unmatched = sorted(module for module, row in _layered().items() if row is None)
        stale = sorted(
            key
            for key in LEGACY_MODULES
            if key not in _sources() or ((row := _classify(key)) is not None and not _violations(key, row))
        )
        report = {"modules in no layer row": unmatched, "stale legacy keys": stale}
        assert not any(report.values()), report
        return
    members = sorted(module for module, row in _layered().items() if row is layer)
    if not members:
        pytest.skip(f"no non-legacy module in the {layer.name} row yet")
    bad = {module: found for module in members if (found := _violations(module, layer))}
    assert not bad, f"imports outside the {layer.name} row: {bad}"
