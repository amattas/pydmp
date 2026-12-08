"""The one deprecation mechanism: ``@deprecated(replacement)`` on functions and classes, and their enumeration.

A deprecated name keeps working until ``removed_in`` and warns ``DeprecationWarning`` at the caller's line,
naming its replacement. ``warnings.deprecated`` (PEP 702) needs Python 3.13 and ``typing_extensions`` is a
runtime dependency pydmp does not take, so type checkers see no static deprecation in 2.x; the runtime
warning, the ``.. deprecated::`` docstring note and the migration guide carry the notice.
"""

import functools
import inspect
import types
import warnings
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from dataclasses import dataclass
from typing import Final, final, overload

_ATTRIBUTE: Final = "__pydmp_deprecated__"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Deprecation:
    """What was deprecated, its replacement and when it goes.

    Attributes:
        qualname: The deprecated class or function as users name it, e.g. ``"AreaSync.arm_sync"``.
        replacement: What to use instead, e.g. ``"DMPPanelSync.arm_areas([n])"``.
        since: The release that deprecated it.
        removed_in: The release that removes it.
        is_class: Whether a class (constructing it warns) rather than a function.
    """

    qualname: str
    replacement: str
    since: str
    removed_in: str
    is_class: bool = False

    @property
    def display(self) -> str:
        """The name as the warning and the migration guide write it: ``AreaSync`` or ``AreaSync.arm_sync()``."""
        return self.qualname if self.is_class else f"{self.qualname}()"

    @property
    def message(self) -> str:
        """The warning text, e.g. ``AreaSync.arm_sync() is deprecated; use …. Removed in 3.0.``."""
        return f"{self.display} is deprecated; use {self.replacement}. Removed in {self.removed_in}."

    @property
    def note(self) -> str:
        """The docstring note appended to the deprecated object."""
        return f"\n\n.. deprecated:: {self.since}\n   Use {self.replacement}. Removed in {self.removed_in}."


def _warning[**P, R](target: Callable[P, R], deprecation: Deprecation) -> Callable[P, R]:
    """Wrap ``target`` so every call warns at the caller's line."""

    @functools.wraps(target)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        warnings.warn(deprecation.message, DeprecationWarning, stacklevel=2)
        return target(*args, **kwargs)

    return wrapper


def _async_warning[**P, R](
    target: Callable[P, Awaitable[R]], deprecation: Deprecation
) -> Callable[P, Coroutine[object, object, R]]:
    """Wrap the coroutine function ``target`` in one, so it stays a coroutine function.

    The warning fires when the coroutine runs; its caller frame is then the awaiting coroutine, so
    ``stacklevel=2`` still names the line that awaited it.
    """

    @functools.wraps(target)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        warnings.warn(deprecation.message, DeprecationWarning, stacklevel=2)
        return await target(*args, **kwargs)

    return wrapper


@final
class _Mark:
    """The decorator returned by :func:`deprecated`."""

    __slots__ = ("_removed_in", "_replacement", "_since")

    def __init__(self, replacement: str, since: str, removed_in: str) -> None:
        self._replacement, self._since, self._removed_in = replacement, since, removed_in

    def _deprecation(self, target: Callable[..., object]) -> Deprecation:
        return Deprecation(
            qualname=target.__qualname__,
            replacement=self._replacement,
            since=self._since,
            removed_in=self._removed_in,
            is_class=isinstance(target, type),
        )

    @overload
    def __call__[C: type[object]](self, target: C) -> C: ...

    @overload
    def __call__[**P, R](self, target: Callable[P, R]) -> Callable[P, R]: ...

    def __call__(self, target: Callable[..., object]) -> Callable[..., object]:
        deprecation = self._deprecation(target)
        if isinstance(target, type):
            # Direct construction warns; ``type.__call__`` adds no Python frame, so stacklevel 2 is the caller.
            # getattr/setattr: mypy rejects reading or assigning __init__ through the class object.
            init: Callable[..., None] = getattr(target, "__init__")  # noqa: B009
            setattr(target, "__init__", _warning(init, deprecation))  # noqa: B010
            marked: Callable[..., object] = target
        elif inspect.iscoroutinefunction(target):
            marked = _async_warning(target, deprecation)
        else:
            marked = _warning(target, deprecation)
        marked.__doc__ = (target.__doc__ or "") + deprecation.note
        setattr(marked, _ATTRIBUTE, deprecation)
        return marked


def deprecated(replacement: str, *, since: str = "2.0", removed_in: str = "3.0") -> _Mark:
    """Mark a function or class as deprecated.

    Calling the function, or constructing the class, warns ``DeprecationWarning`` at the caller's line with
    "``<name>`` is deprecated; use ``<replacement>``. Removed in ``<removed_in>``." A coroutine function stays
    a coroutine function and warns when its coroutine runs, at the line that awaits it. The object gains a
    ``.. deprecated::`` docstring note and the ``__pydmp_deprecated__`` attribute that
    :func:`iter_deprecated` reads. Decorate each deprecated member where it is defined, so its
    ``__qualname__`` is the name users call.

    Args:
        replacement: What to use instead.
        since: The release that deprecates it.
        removed_in: The release that removes it.

    Returns:
        The decorator; it keeps the target's signature.
    """
    return _Mark(replacement, since, removed_in)


def _deprecation_of(obj: object) -> Deprecation | None:
    found = getattr(obj, "__dict__", {}).get(_ATTRIBUTE)
    return found if isinstance(found, Deprecation) else None


def iter_deprecated(*roots: object) -> Iterator[tuple[object, Deprecation]]:
    """Enumerate deprecated objects.

    Args:
        *roots: Modules (their ``__all__`` objects are walked) or classes.

    Yields:
        Each deprecated object and its :class:`Deprecation`: a walked object itself, then the members
        defined in a walked class.
    """
    for root in roots:
        names = getattr(root, "__all__", ()) if isinstance(root, types.ModuleType) else ()
        for obj in [getattr(root, name) for name in names] or [root]:
            members = [obj, *vars(obj).values()] if isinstance(obj, type) else [obj]
            for member in members:
                if (deprecation := _deprecation_of(member)) is not None:
                    yield member, deprecation
