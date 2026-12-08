"""Module and function size gate (spec §5.1) and the ``src/`` ruff baseline guard (spec §5.2).

Every module under ``src/pydmp``, ``scripts`` and ``fuzz`` stays within ``MAX_MODULE_LINES`` lines and
every function or method within ``MAX_FUNCTION_LINES`` lines (``def`` line to ``end_lineno``, decorators
excluded). There is no exemption list: an oversize item fails the gate. ``ruff.toml`` may carry per-file
ignores that reach ``src/`` (by path, glob, basename, negation, brace alternation, a trailing ``/``, ``.``
or ``..`` segments, an absolute path, the ``extend-`` table, under ``[lint]`` or the deprecated top level)
only for the policy codes in ``POLICY_SRC_IGNORES``; it may not exclude ``src/`` files or ``extend``
another config, and no ``.ruff.toml`` at the root or ruff config under ``src/`` may exist. A key or
exclude entry naming the root or anything outside it (``../**``, an absolute parent, ``/**``) counts as
reaching ``src/``.
"""

import ast
import posixpath
import sys
import tomllib
from collections.abc import Callable, Iterator, Mapping
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Final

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


def _normalise(pattern: str) -> str | None:
    # Ruff resolves patterns against the project root, so a trailing ``/``, ``.``/``..`` segments (also one
    # that leaves the root and re-enters through its own name) and an absolute path under the root all
    # name the same files as their plain relative form. ``None``: the root itself or a pattern outside it
    # (``../**``, ``/**``, an absolute parent), which can glob back down into ``src/``.
    root = ROOT.as_posix()
    resolved = posixpath.normpath(posixpath.join(root, pattern))
    if not resolved.startswith(f"{root}/"):
        return None
    return resolved.removeprefix(f"{root}/")


def _applies_to_src(pattern: str) -> bool:
    # Ruff matches an ignore or exclude pattern against the path and the basename (exclude also against
    # directories), and ``!`` negates it (so a negated pattern covers ``src/``). ``fnmatch`` cannot expand
    # globset's ``{a,b}`` alternation, so a brace pattern is flagged; ``*`` also crosses ``/``. Both err
    # towards flagging.
    if pattern.startswith("!") or "{" in pattern:
        return True
    relative = _normalise(pattern)
    return relative is None or any(
        fnmatch(path.relative_to(ROOT).as_posix(), relative) or fnmatch(path.name, relative)
        for path in (ROOT / "src", *(ROOT / "src").rglob("*"))
        if "__pycache__" not in path.parts
    )


def _config_tables(config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    # Ruff still honours the deprecated top-level linter keys (it only warns), so both levels are read.
    return config, config.get("lint", {})


def _shadowing_configs() -> list[str]:
    # A root ``.ruff.toml`` takes precedence over ``ruff.toml``; a config under ``src/`` governs its subtree.
    found = [".ruff.toml"] if (ROOT / ".ruff.toml").exists() else []
    return found + sorted(
        path.relative_to(ROOT).as_posix()
        for name in ("ruff.toml", ".ruff.toml", "pyproject.toml")
        for path in (ROOT / "src").rglob(name)
    )


def test_src_ruff_baseline_is_empty() -> None:
    assert not (shadowing := _shadowing_configs()), f"src baseline not empty: unchecked configs {shadowing}"
    config = tomllib.loads(RUFF_TOML.read_text(encoding="utf-8"))
    assert "extend" not in config, "src baseline not empty: ruff.toml extends an unchecked config"
    tables = _config_tables(config)
    ignores = [
        item
        for table in tables
        for name in ("per-file-ignores", "extend-per-file-ignores")
        for item in table.get(name, {}).items()
    ]
    debt = {
        key: sorted(extra)
        for key, codes in ignores
        if _applies_to_src(key) and (extra := set(codes) - POLICY_SRC_IGNORES.get(key, frozenset()))
    }
    assert not debt, f"src baseline not empty: {debt}"
    excluded = [
        pattern
        for table in tables
        for name in ("exclude", "extend-exclude")
        for pattern in table.get(name, [])
        if _applies_to_src(pattern)
    ]
    assert not excluded, f"src baseline not empty: excluded from ruff {excluded}"


_IGNORE: Final = ' = ["C901"]'


@pytest.mark.parametrize(
    ("file", "header", "line"),
    [
        pytest.param(
            "ruff.toml",
            "[lint.per-file-ignores]",
            f'"src/pydmp/panel/core.py"{_IGNORE}',
            id="path",
        ),
        pytest.param(
            "ruff.toml",
            "[lint.per-file-ignores]",
            f'"**/panel/core.py"{_IGNORE}',
            id="glob",
        ),
        pytest.param("ruff.toml", "[lint.per-file-ignores]", f'"core.py"{_IGNORE}', id="basename"),
        pytest.param(
            "ruff.toml",
            "[lint.per-file-ignores]",
            f'"!tests/**"{_IGNORE}',
            id="negated",
        ),
        pytest.param(
            "ruff.toml",
            "[lint.per-file-ignores]",
            f'"{{src,tests}}/**"{_IGNORE}',
            id="brace",
        ),
        pytest.param(
            "ruff.toml",
            "[lint.extend-per-file-ignores]",
            f'"src/pydmp/panel/core.py"{_IGNORE}',
            id="extend-table",
        ),
        pytest.param(
            "ruff.toml",
            "[per-file-ignores]",
            f'"src/**"{_IGNORE}',
            id="top-level-table",
        ),
        pytest.param(
            "ruff.toml",
            "[extend-per-file-ignores]",
            f'"src/**"{_IGNORE}',
            id="top-level-extend-table",
        ),
        pytest.param("ruff.toml", "", 'exclude = ["src"]', id="exclude-dir"),
        pytest.param("ruff.toml", "", 'extend-exclude = ["core.py"]', id="extend-exclude"),
        pytest.param(
            "ruff.toml",
            "[lint]",
            'exclude = ["src/pydmp/panel/core.py"]',
            id="lint-exclude",
        ),
        pytest.param("ruff.toml", "", 'extend-exclude = ["src/"]', id="trailing-slash"),
        pytest.param(
            "ruff.toml",
            "[lint.per-file-ignores]",
            f'"tests/../src/pydmp/panel/core.py"{_IGNORE}',
            id="dotdot",
        ),
        pytest.param("ruff.toml", "", 'exclude = ["src/./pydmp"]', id="dot-segment"),
        pytest.param(
            "ruff.toml",
            "[lint.per-file-ignores]",
            f'"{{root}}/src/pydmp/panel/core.py"{_IGNORE}',
            id="absolute",
        ),
        pytest.param(
            "ruff.toml",
            "[lint.per-file-ignores]",
            f'"../{{rootname}}/src/pydmp/panel/core.py"{_IGNORE}',
            id="dotdot-through-root",
        ),
        pytest.param("ruff.toml", "", 'extend-exclude = ["{root}/../{rootname}/src"]', id="absolute-dotdot"),
        pytest.param("ruff.toml", "", 'extend-exclude = ["."]', id="root-dot"),
        pytest.param("ruff.toml", "", 'extend-exclude = ["./"]', id="root-dot-slash"),
        pytest.param("ruff.toml", "", 'extend-exclude = ["{root}"]', id="root-absolute"),
        pytest.param("ruff.toml", "", 'extend-exclude = ["../**"]', id="parent-glob"),
        pytest.param("ruff.toml", "", 'extend-exclude = ["../*/src/**"]', id="parent-star-src"),
        pytest.param("ruff.toml", "", 'extend-exclude = ["{parent}/**"]', id="abs-parent-glob"),
        pytest.param("ruff.toml", "[lint.per-file-ignores]", f'"/**"{_IGNORE}', id="fs-root-glob"),
        pytest.param("ruff.toml", "", 'extend = "base.toml"', id="extend-config"),
        pytest.param(".ruff.toml", "", "", id="shadowing-root-config"),
        pytest.param("src/pydmp/ruff.toml", "", "", id="nested-config"),
        pytest.param("src/pydmp/pyproject.toml", "", "", id="nested-pyproject"),
    ],
)
def test_src_ruff_baseline_guard_sees_every_form(
    file: str,
    header: str,
    line: str,
    *,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "src/pydmp/panel").mkdir(parents=True)
    (tmp_path / "src/pydmp/panel/core.py").touch()
    text = RUFF_TOML.read_text(encoding="utf-8")
    line = line.replace("{rootname}", tmp_path.name).replace("{root}", tmp_path.as_posix())
    line = line.replace("{parent}", tmp_path.parent.as_posix())
    if file == "ruff.toml" and not header:
        text = f"{line}\n{text}"
    elif file == "ruff.toml":
        text = text if f"{header}\n" in text else f"{text}\n{header}\n"
        text = text.replace(f"{header}\n", f"{header}\n{line}\n")
    else:
        (tmp_path / file).write_text("", encoding="utf-8")
    (tmp_path / "ruff.toml").write_text(text, encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "RUFF_TOML", tmp_path / "ruff.toml")
    with pytest.raises(AssertionError, match="src baseline not empty"):
        test_src_ruff_baseline_is_empty()
