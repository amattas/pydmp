"""The Python examples in the README and the guide use only the public, non-deprecated 2.0 API.

Each ```` ```python ```` fence must compile (top-level ``await`` allowed), every ``import`` from pydmp must
resolve, and every method called on a value (anything but a module the fence imports) must be a public
member of a class the 2.0 surface exports. Nothing may name a member ``pydmp._compat.deprecated`` marks.
Fences titled ``1.x`` (the migration guide's "before" snippets) are skipped.
"""

import ast
import functools
import importlib
import inspect
import re
import textwrap
from pathlib import Path
from typing import Final

import pytest

import pydmp
from pydmp._compat import iter_deprecated
from tests.test_public_api import IMPORT_POINTS, _exported

ROOT: Final = Path(__file__).resolve().parents[2]
DOCS: Final = (ROOT / "README.md", ROOT / "docs" / "index.md", *sorted((ROOT / "docs" / "guide").glob("*.md")))
FENCE: Final = re.compile(r"^(?P<indent>[ \t]*)```python(?P<info>[^\n]*)\n(?P<body>.*?)^(?P=indent)```", re.M | re.S)
# Public import points for examples: the signature-type points plus the documented test double.
EXAMPLE_POINTS: Final = (*IMPORT_POINTS, "pydmp.testing")


def _fences(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    return [textwrap.dedent(m["body"]) for m in FENCE.finditer(text) if 'title="1.x"' not in m["info"]]


@functools.cache
def _deprecated_names() -> frozenset[str]:
    """``AreaSync`` and ``update_status``: the last component of every deprecated qualified name."""
    return frozenset(deprecation.qualname.rpartition(".")[2] for _, deprecation in iter_deprecated(pydmp))


@functools.cache
def _public_members() -> frozenset[str]:
    """Every public member name of every class an example may import."""
    objects = [obj for point in EXAMPLE_POINTS for obj in _exported(importlib.import_module(point)).values()]
    return frozenset(name for obj in objects if inspect.isclass(obj) for name in dir(obj) if not name.startswith("_"))


def _import_problems(node: ast.Import | ast.ImportFrom, modules: set[str]) -> list[str]:
    """Check one import; record the names it binds to modules in ``modules``."""
    if isinstance(node, ast.Import):
        modules.update((alias.asname or alias.name).partition(".")[0] for alias in node.names)
        return []
    if not (node.module or "").startswith("pydmp"):
        modules.update(alias.asname or alias.name for alias in node.names)
        return []
    source = importlib.import_module(node.module or "")
    problems = [f"{node.module} has no {a.name}" for a in node.names if not hasattr(source, a.name)]
    problems += [f"imports deprecated {a.name}" for a in node.names if a.name in _deprecated_names()]
    return problems


def _call_problems(node: ast.Call, modules: set[str]) -> list[str]:
    func = node.func
    if isinstance(func, ast.Name):
        return [f"calls deprecated {func.id}()"] if func.id in _deprecated_names() else []
    if not isinstance(func, ast.Attribute) or (isinstance(func.value, ast.Name) and func.value.id in modules):
        return []
    if func.attr in _deprecated_names():
        return [f"calls deprecated .{func.attr}()"]
    return [] if func.attr in _public_members() else [f"calls .{func.attr}(), not a public 2.0 member"]


def _fence_problems(source: str) -> list[str]:
    tree = compile(source, "<fence>", "exec", flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    nodes = list(ast.walk(tree))
    modules: set[str] = set()  # filled by the imports, read by the calls
    problems = [p for n in nodes if isinstance(n, ast.Import | ast.ImportFrom) for p in _import_problems(n, modules)]
    problems += [p for n in nodes if isinstance(n, ast.Call) for p in _call_problems(n, modules)]
    return problems


@pytest.mark.parametrize(
    ("fence", "problem"),
    [
        pytest.param(
            "import pydmp\npydmp.AreaSync(None, 1)\n", "calls deprecated .AreaSync()", id="deprecated-via-module"
        ),
        pytest.param("import pydmp\npydmp.connect_panel()\n", "pydmp has no connect_panel", id="missing-module-member"),
        pytest.param("from pydmp import testing\ntesting.FakePanel()\n", None, id="pydmp-submodule-member"),
        pytest.param("import asyncio\nasyncio.run(main())\n", None, id="stdlib-module-call"),
        pytest.param("panel.join()\n", "calls .join(), not a public 2.0 member", id="builtin-inherited-method"),
    ],
)
def test_fence_check_flags(fence: str, problem: str | None) -> None:
    assert _fence_problems(fence) == ([problem] if problem else [])


@pytest.mark.parametrize(
    "path", [pytest.param(path, id=path.relative_to(ROOT).as_posix()) for path in DOCS if _fences(path)]
)
def test_doc_python_fences_use_public_api(path: Path) -> None:
    problems = {f"fence {n}": found for n, fence in enumerate(_fences(path), 1) if (found := _fence_problems(fence))}
    assert not problems, problems
