"""Module and function size gate (spec §5.1).

Every module under ``src/pydmp``, ``scripts`` and ``fuzz`` stays within ``MAX_MODULE_LINES`` lines and
every function or method within ``MAX_FUNCTION_LINES`` lines (``def`` line to ``end_lineno``, decorators
excluded). Today's oversize items are listed in the exemption maps with the PR that splits or deletes them
and a line ceiling measured when the gate was adopted. The maps may only shrink: the test asserts exact
equality, so an item that is fixed but keeps its exemption fails as well, and an exempt item that grows past
its ceiling fails. A later PR may lower a ceiling, never raise it.
"""

import ast
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Final

import pytest

ROOT: Final = Path(__file__).resolve().parents[1]
SCANNED: Final = ("src/pydmp", "scripts", "fuzz")
MAX_MODULE_LINES: Final = 400
MAX_FUNCTION_LINES: Final = 50

# Exempt item -> (number of the PR that removes it, line ceiling).
MODULE_EXEMPT: Final[dict[str, tuple[int, int]]] = {
    "src/pydmp/cli.py": (2, 842),
    "src/pydmp/panel.py": (5, 681),
    "src/pydmp/protocol.py": (5, 482),
}
FUNCTION_EXEMPT: Final[dict[str, tuple[int, int]]] = {
    "src/pydmp/cli.py::arm_cmd": (2, 57),
    "src/pydmp/crypto.py::DMPCrypto.encrypt_string": (12, 65),
    "src/pydmp/panel.py::DMPPanel.connect": (5, 56),
    "src/pydmp/panel.py::DMPPanel.start_keepalive": (5, 51),
    "src/pydmp/protocol.py::DMPProtocol.decode_response": (5, 131),
    "src/pydmp/protocol.py::DMPProtocol._parse_status_line": (5, 68),
    "src/pydmp/protocol.py::DMPProtocol._parse_user_codes_line": (5, 78),
    "src/pydmp/status_parser.py::parse_s3_message": (10, 90),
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
