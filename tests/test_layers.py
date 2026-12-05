"""Layer import gate (spec §9.3).

Every module of ``src/pydmp`` except the ``pydmp`` facade is classified into a layer row by its longest
dotted-prefix match, and every ``pydmp`` import it makes (absolute or relative, lazy or under
``TYPE_CHECKING``) must resolve to a module the row allows. Modules that predate the layering are listed
in ``LEGACY_MODULES`` and removed before classification; the map may only shrink, so the
``unclassified`` row fails on a key naming a missing module or a module that would pass its row.
"""

import ast
from collections.abc import Callable, Iterator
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
    "pydmp.cli.control": 5,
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
    "pydmp.wire.pages._legacy": 12,
    "pydmp.zone": 5,
}

# Importer -> modules it may import only under ``if TYPE_CHECKING:`` (spec §3.3 typing edge: the exception
# attributes are typed with ``wire`` types, while ``wire.replies`` imports ``exceptions`` at runtime).
# Shrink-only: the ``type-checking-edges`` row fails on an edge that is unused or imported at runtime.
TYPE_CHECKING_EDGES: Final[dict[str, frozenset[str]]] = {
    "pydmp.exceptions": frozenset({"pydmp.wire.codes", "pydmp.wire.replies"}),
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


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _import_nodes(node: ast.AST, *, guarded: bool = False) -> Iterator[tuple[ast.Import | ast.ImportFrom, bool]]:
    """Yield every import under ``node`` with whether it sits in an ``if TYPE_CHECKING:`` body."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.Import | ast.ImportFrom):
            yield child, guarded
        elif isinstance(child, ast.If) and _is_type_checking(child.test):
            for stmt in child.body:
                yield from _import_nodes(ast.Module(body=[stmt], type_ignores=[]), guarded=True)
            for stmt in child.orelse:
                yield from _import_nodes(ast.Module(body=[stmt], type_ignores=[]), guarded=guarded)
        else:
            yield from _import_nodes(child, guarded=guarded)


def _imports(module: str, *, runtime_only: bool = False) -> set[str]:
    """Resolve every ``pydmp`` import of ``module`` to the module it names (optionally runtime imports only)."""
    path = _sources()[module]
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    targets = set()
    for node, guarded in _import_nodes(ast.parse(path.read_text(encoding="utf-8"))):
        if guarded and runtime_only:
            continue
        if isinstance(node, ast.Import):
            targets |= {alias.name for alias in node.names}
            continue
        base = node.module or ""
        if node.level:
            anchor = package.rsplit(".", node.level - 1)[0]
            base = f"{anchor}.{base}" if base else anchor
        for alias in node.names:
            submodule = f"{base}.{alias.name}"
            targets.add(submodule if submodule in _sources() else base)
    return {target for target in targets if target == FACADE or target.startswith(FACADE + ".")}


def _typing_only(module: str) -> set[str]:
    return _imports(module) - _imports(module, runtime_only=True)


def _violations(module: str, layer: Layer) -> list[str]:
    exempt = _typing_only(module) & TYPE_CHECKING_EDGES.get(module, frozenset())
    return sorted(target for target in _imports(module) - exempt if not layer.allows(target))


def _layered() -> dict[str, Layer | None]:
    return {module: _classify(module) for module in _sources() if module != FACADE and module not in LEGACY_MODULES}


# Spec §3.4 "no raw path to the socket": who may frame a request and who may put it on the wire.
RAW_FRAME_USERS: Final = ("pydmp.wire.framing", "pydmp.session.session", "pydmp.testing")
WIRE_CALLERS: Final = ("pydmp.session",)


def _raw_frame_sites(module: str) -> tuple[bool, bool]:
    """Whether ``module`` names ``encode_request`` and whether it calls an ``.exchange(...)``."""
    tree = ast.parse(_sources()[module].read_text(encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}
    calls = any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "exchange"
        for node in ast.walk(tree)
    )
    return "encode_request" in names, calls


def _raw_frame() -> dict[str, list[str]]:
    sites = {module: _raw_frame_sites(module) for module in _sources()}
    framers = [m for m, (frames, _) in sites.items() if frames and not any(_under(m, p) for p in RAW_FRAME_USERS)]
    senders = [m for m, (_, sends) in sites.items() if sends and not any(_under(m, p) for p in WIRE_CALLERS)]
    return {"encode_request outside the session": framers, "Transport.exchange outside session/": senders}


def _unclassified() -> dict[str, list[str]]:
    unmatched = sorted(module for module, row in _layered().items() if row is None)
    stale = sorted(
        key
        for key in LEGACY_MODULES
        if key not in _sources() or ((row := _classify(key)) is not None and not _violations(key, row))
    )
    return {"modules in no layer row": unmatched, "stale legacy keys": stale}


def _type_checking_edges() -> dict[str, list[str]]:
    edges = [(module, target) for module, targets in TYPE_CHECKING_EDGES.items() for target in sorted(targets)]
    unused = [f"{m} -> {t}" for m, t in edges if t not in _imports(m)]
    runtime = [f"{m} -> {t}" for m, t in edges if t in _imports(m, runtime_only=True)]
    allowed = [f"{m} -> {t}" for m, t in edges if (row := _classify(m)) is not None and row.allows(t)]
    return {"unused edges": unused, "edges imported at runtime": runtime, "edges the row already allows": allowed}


_GLOBAL_ROWS: Final[dict[str, Callable[[], dict[str, list[str]]]]] = {
    "unclassified": _unclassified,
    "type-checking-edges": _type_checking_edges,
    "raw-frame": _raw_frame,
}


@pytest.mark.parametrize(
    "layer",
    [
        *(pytest.param(row, id=row.name) for row in LAYERS),
        *(pytest.param(name, id=name) for name in _GLOBAL_ROWS),
    ],
)
def test_layers(layer: Layer | str) -> None:
    if isinstance(layer, str):
        report = _GLOBAL_ROWS[layer]()
        assert not any(report.values()), report
        return
    members = sorted(module for module, row in _layered().items() if row is layer)
    if not members:
        pytest.skip(f"no non-legacy module in the {layer.name} row yet")
    bad = {module: found for module in members if (found := _violations(module, layer))}
    assert not bad, f"imports outside the {layer.name} row: {bad}"
