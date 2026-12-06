"""Module and function size gate (spec §5.1).

Every module under ``src/pydmp``, ``scripts`` and ``fuzz`` stays within ``MAX_MODULE_LINES`` lines and
every function or method within ``MAX_FUNCTION_LINES`` lines (``def`` line to ``end_lineno``, decorators
excluded). Today's oversize items are listed in the exemption maps with the PR that splits or deletes them
and a line ceiling measured when the gate was adopted. The maps may only shrink: the test asserts exact
equality, so an item that is fixed but keeps its exemption fails as well, and an exempt item that grows past
its ceiling fails. A later PR may lower a ceiling, never raise it.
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

# Exempt item -> (number of the PR that removes it, line ceiling).
MODULE_EXEMPT: Final[dict[str, tuple[int, int]]] = {}
FUNCTION_EXEMPT: Final[dict[str, tuple[int, int]]] = {}

RUFF_TOML: Final = ROOT / "ruff.toml"

# The only ``src/`` per-file ignores allowed in ``ruff.toml``: policy, never grandfathered debt. Each entry
# carries a one-line reason and is added in the same commit as its ``ruff.toml`` line.
POLICY_SRC_IGNORES: Final[Mapping[str, frozenset[str]]] = {}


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
    ("measure", "exempt"),
    [
        pytest.param(_oversize_modules, MODULE_EXEMPT, id="modules"),
        pytest.param(_oversize_functions, FUNCTION_EXEMPT, id="functions"),
    ],
)
def test_code_size(measure: Callable[[], dict[str, int]], exempt: dict[str, tuple[int, int]]) -> None:
    found = measure()
    new = {item: n for item, n in found.items() if item not in exempt}
    grown = {item: n for item, n in found.items() if item in exempt and n > exempt[item][1]}
    stale = sorted(set(exempt) - set(found))
    report = {
        "new violators (item: lines)": new,
        "exempt items grown (item: lines)": grown,
        "stale exemptions": stale,
    }
    assert not any(report.values()), report


def test_src_ruff_baseline_is_empty() -> None:
    ignores = tomllib.loads(RUFF_TOML.read_text(encoding="utf-8"))["lint"]["per-file-ignores"]
    debt = {
        key: sorted(extra)
        for key, codes in ignores.items()
        if key.startswith("src/") and (extra := set(codes) - POLICY_SRC_IGNORES.get(key, frozenset()))
    }
    assert not debt, f"src baseline not empty: {debt}"
