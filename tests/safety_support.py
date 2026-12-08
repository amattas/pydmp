"""Checkers behind the tier-marking test and the safety page: a secret-field type walker and an AST scan."""

import ast
import dataclasses
import inspect
import types
import typing
from collections.abc import Iterator


def _types_in(annotation: object) -> Iterator[object]:
    """``annotation`` and every type argument nested in it (``list[X] | None`` yields the union, list, X, None)."""
    yield annotation
    for arg in typing.get_args(annotation):
        yield from _types_in(arg)


def secret_fields(annotation: object, seen: frozenset[type] = frozenset()) -> list[str]:
    """Every ``Class.field`` declared ``repr=False`` on a dataclass reachable from ``annotation``.

    Args:
        annotation: A resolved type annotation (e.g. a method's return type).
        seen: Dataclasses already walked (cycle guard).

    Returns:
        The secret fields, in discovery order.
    """
    found: list[str] = []
    for tp in _types_in(annotation):
        if not (isinstance(tp, type) and dataclasses.is_dataclass(tp)) or tp in seen:
            continue
        hints = typing.get_type_hints(tp)
        for field in dataclasses.fields(tp):
            if not field.repr:
                found.append(f"{tp.__name__}.{field.name}")
            found.extend(secret_fields(hints[field.name], seen | {tp}))
    return list(dict.fromkeys(found))


def secret_returning_methods(cls: type[object]) -> dict[str, list[str]]:
    """Public methods of ``cls`` whose return type reaches a ``repr=False`` dataclass field, with those fields.

    Args:
        cls: The class to scan.

    Returns:
        Method name -> its secret fields, for every method that returns at least one.
    """
    methods = {}
    for name in sorted(dir(cls)):
        member = inspect.getattr_static(cls, name)
        if name.startswith("_") or not isinstance(member, types.FunctionType):
            continue
        fields = secret_fields(typing.get_type_hints(member).get("return"))
        if fields:
            methods[name] = fields
    return methods


def _is_hazardous(decorator: ast.expr) -> bool:
    func = decorator.func if isinstance(decorator, ast.Call) else None
    return (isinstance(func, ast.Name) and func.id == "hazardous") or (
        isinstance(func, ast.Attribute) and func.attr == "hazardous"
    )


def _referenced(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


def undecorated_references(source: str, names: frozenset[str]) -> list[str]:
    """Functions in ``source`` whose body names one of ``names`` without being ``@hazardous(...)``.

    Args:
        source: Python source text.
        names: Registry names of the hazardous specs (e.g. ``{"SET_CLOCK"}``).

    Returns:
        ``"<function>:<line>"`` per offending function.
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if any(_is_hazardous(decorator) for decorator in node.decorator_list):
            continue
        if any(_referenced(child) in names for statement in node.body for child in ast.walk(statement)):
            found.append(f"{node.name}:{node.lineno}")
    return found
