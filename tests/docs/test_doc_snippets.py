"""The Python examples in the README and the guide use only the public, non-deprecated 2.0 API.

Each ```` ```python ```` fence must compile (top-level ``await`` allowed), every ``import`` from pydmp must
resolve, every call on a pydmp module the fence imports must name a member of that module, and every method
called on a value (anything but an imported module) must be a public member a pydmp class of the 2.0 surface
defines. Nothing may name a member ``pydmp._compat.deprecated`` marks.
Fences titled ``1.x`` (the migration guide's "before" snippets) are skipped.
The README is also PyPI's long description, so every link in it is an absolute URL, and its docs links name
files and headings of one release tag (the hosted ``latest`` docs are the newest stable line, which a pre-release
never publishes).
"""

import ast
import functools
import importlib
import importlib.util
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
REPO_DOC_LINK: Final = re.compile(
    r"https://github\.com/amattas/pydmp/blob/(?P<ref>[^/]+)/(?P<path>docs/[^)#\s]+)(?:#(?P<anchor>[^)\s]+))?"
)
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
    """Every public member name a pydmp class an example may import defines (not one inherited from builtins)."""
    objects = [obj for point in EXAMPLE_POINTS for obj in _exported(importlib.import_module(point)).values()]
    classes = {k for obj in objects if inspect.isclass(obj) for k in obj.__mro__ if k.__module__.startswith("pydmp")}
    return frozenset(name for k in classes for name in vars(k) if not name.startswith("_"))


def _module_exists(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:  # a missing parent package
        return False


def _import_problems(node: ast.Import | ast.ImportFrom, modules: dict[str, str | None]) -> list[str]:
    """Check one import; map each name it binds to a module to that pydmp module, or None outside pydmp."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            bound = alias.asname or alias.name.partition(".")[0]
            module = alias.name if alias.asname else bound
            modules[bound] = module if module.startswith("pydmp") else None
        return [f"no module {a.name}" for a in node.names if a.name.startswith("pydmp") and not _module_exists(a.name)]
    if not (node.module or "").startswith("pydmp"):
        modules.update(dict.fromkeys((alias.asname or alias.name for alias in node.names), None))
        return []
    if not _module_exists(node.module or ""):
        return [f"no module {node.module}"]
    source = importlib.import_module(node.module or "")
    for alias in node.names:
        submodule = f"{source.__name__}.{alias.name}"
        if hasattr(source, "__path__") and importlib.util.find_spec(submodule):
            importlib.import_module(submodule)  # ``from pydmp import testing`` binds a submodule
        if inspect.ismodule(member := getattr(source, alias.name, None)):
            modules[alias.asname or alias.name] = member.__name__
    problems = [f"{node.module} has no {a.name}" for a in node.names if not hasattr(source, a.name)]
    problems += [f"imports deprecated {a.name}" for a in node.names if a.name in _deprecated_names()]
    return problems


def _receiver_module(receiver: ast.expr, modules: dict[str, str | None]) -> str | None:
    """The module a call receiver such as ``pydmp.testing`` names, or None when it is not a module."""
    parts: list[str] = []
    while isinstance(receiver, ast.Attribute):
        parts.insert(0, receiver.attr)
        receiver = receiver.value
    if not isinstance(receiver, ast.Name) or receiver.id not in modules:
        return None
    if (root := modules[receiver.id]) is None:
        return receiver.id  # a module outside pydmp: not checked
    path = ".".join((root, *parts))
    return path if _module_exists(path) else None


def _call_problems(node: ast.Call, modules: dict[str, str | None]) -> list[str]:
    func = node.func
    if isinstance(func, ast.Name):
        return [f"calls deprecated {func.id}()"] if func.id in _deprecated_names() else []
    if not isinstance(func, ast.Attribute):
        return []
    if func.attr in _deprecated_names():
        return [f"calls deprecated .{func.attr}()"]
    if (module := _receiver_module(func.value, modules)) is not None:
        missing = module.startswith("pydmp") and not hasattr(importlib.import_module(module), func.attr)
        return [f"{module} has no {func.attr}"] if missing else []
    return [] if func.attr in _public_members() else [f"calls .{func.attr}(), not a public 2.0 member"]


def _fence_problems(source: str) -> list[str]:
    tree = compile(source, "<fence>", "exec", flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    nodes = list(ast.walk(tree))
    modules: dict[str, str | None] = {}  # filled by the imports, read by the calls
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
        pytest.param("from pydmp import DMPProtocol\n", "pydmp has no DMPProtocol", id="import-missing-name"),
        pytest.param("from pydmp import AreaSync\n", "imports deprecated AreaSync", id="import-deprecated-name"),
        pytest.param("import pydmp.protocol\n", "no module pydmp.protocol", id="import-missing-module"),
        pytest.param("from pydmp.protocol import X\n", "no module pydmp.protocol", id="import-from-missing-module"),
        pytest.param("import pydmp.testing\npydmp.testing.FakePanel()\n", None, id="dotted-submodule-call"),
        pytest.param("AreaSync(panel, 1)\n", "calls deprecated AreaSync()", id="deprecated-bare-call"),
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


def _github_anchors(path: Path) -> set[str]:
    """GitHub's heading anchors: lower case, punctuation dropped, each space a hyphen."""
    headings = re.findall(r"^#+ (.+)$", path.read_text(encoding="utf-8"), re.M)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


def test_readme_links_resolve() -> None:
    """README.md is the PyPI long description: a relative link resolves under pypi.org and 404s, and a hosted
    ``latest`` link opens the newest stable line's docs, not this release's."""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert not (relative := re.findall(r"\]\((?!https?://|#)([^)\s]+)\)", text)), relative
    assert "amattas.github.io/pydmp/latest/" not in text
    links = list(REPO_DOC_LINK.finditer(text))
    assert len({link["ref"] for link in links}) == 1, "docs links name one release tag"
    broken = [
        link[0]
        for link in links
        if not (target := ROOT / link["path"]).is_file()
        or (link["anchor"] is not None and link["anchor"] not in _github_anchors(target))
    ]
    assert not broken, broken
