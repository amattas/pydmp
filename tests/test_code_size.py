"""Module and function size gate (spec §5.1) and the ``src/`` ruff baseline guard (spec §5.2).

Every module under ``src/pydmp``, ``scripts`` and ``fuzz`` stays within ``MAX_MODULE_LINES`` lines and
every function or method within ``MAX_FUNCTION_LINES`` lines (``def`` line to ``end_lineno``, decorators
excluded). There is no exemption list: an oversize item fails the gate. ``ruff.toml`` may carry ``src/``
per-file ignores only for the policy codes in ``POLICY_SRC_IGNORES``.
"""

import ast
import tomllib
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Final

import pytest

ROOT: Final = Path(__file__).resolve().parents[1]
SCANNED: Final = ("src/pydmp", "scripts", "fuzz")
MAX_MODULE_LINES: Final = 400
MAX_FUNCTION_LINES: Final = 50

RUFF_TOML: Final = ROOT / "ruff.toml"

# The only ``src/`` per-file ignores allowed in ``ruff.toml``: policy, never grandfathered debt. Each entry
# carries a one-line reason and is added in the same commit as its ``ruff.toml`` line.
POLICY_SRC_IGNORES: Final[Mapping[str, frozenset[str]]] = {
    # Sole aiomqtt importer behind BrokerClient (spec §3.14).
    "src/pydmp/mqtt/client.py": frozenset({"TID251"}),
}


def _sources() -> Iterator[tuple[str, str]]:
    for top in SCANNED:
        for path in sorted((ROOT / top).rglob("*.py")):
            if "__pycache__" not in path.parts:
                yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


def _function_lengths(node: ast.AST, prefix: str) -> Iterator[tuple[str, int]]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            name = f"{prefix}{child.name}"
            if not isinstance(child, ast.ClassDef):
                yield name, (child.end_lineno or child.lineno) - child.lineno + 1
            yield from _function_lengths(child, f"{name}.")
        else:
            yield from _function_lengths(child, prefix)


def _oversize_modules() -> dict[str, int]:
    lengths = {path: len(text.splitlines()) for path, text in _sources()}
    return {path: n for path, n in lengths.items() if n > MAX_MODULE_LINES}


def _oversize_functions() -> dict[str, int]:
    return {
        f"{path}::{name}": n
        for path, text in _sources()
        for name, n in _function_lengths(ast.parse(text), "")
        if n > MAX_FUNCTION_LINES
    }


@pytest.mark.parametrize(
    "measure",
    [
        pytest.param(_oversize_modules, id="modules"),
        pytest.param(_oversize_functions, id="functions"),
    ],
)
def test_code_size(measure: Callable[[], dict[str, int]]) -> None:
    oversize = measure()
    assert not oversize, f"oversize (item: lines): {oversize}"


def test_src_ruff_baseline_is_empty() -> None:
    ignores = tomllib.loads(RUFF_TOML.read_text(encoding="utf-8"))["lint"]["per-file-ignores"]
    debt = {
        key: sorted(extra)
        for key, codes in ignores.items()
        if key.startswith("src/") and (extra := set(codes) - POLICY_SRC_IGNORES.get(key, frozenset()))
    }
    assert not debt, f"src baseline not empty: {debt}"
