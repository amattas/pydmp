"""One-line sync delegations: ``name = _sync(AsyncClass.name)`` and ``name = _sync_property(AsyncClass.name)``."""

import functools
from collections.abc import Callable, Coroutine
from typing import Concatenate, Protocol, Self, final, overload

from ._runner import LoopThread


class SyncFacade[T](Protocol):
    """A sync object that runs the coroutines of ``_target`` on ``_runner``."""

    @property
    def _runner(self) -> LoopThread: ...

    @property
    def _target(self) -> T: ...


async def _on_loop[**P, R](fn: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Run the plain (non-coroutine) callable ``fn`` as a coroutine, so ``LoopThread.run`` calls it on the loop."""
    return fn(*args, **kwargs)


def _sync[T, **P, R](
    fn: Callable[Concatenate[T, P], Coroutine[object, object, R]],
) -> Callable[Concatenate[SyncFacade[T], P], R]:
    """Mirror the coroutine method ``fn`` as a blocking method of a sync facade.

    The wrapper runs ``fn`` on the facade's loop thread and returns its result; its exceptions propagate
    unchanged. ``functools.wraps`` copies the name, docstring and ``__dict__`` (so ``__pydmp_*`` marks reach
    the sync member) and sets ``__wrapped__``, so ``inspect.signature`` shows the async parameters.

    Args:
        fn: The async method, taken from its class (``DMPPanel.arm_areas``).

    Returns:
        The sync method.

    Raises:
        TypeError: If ``fn`` is deprecated: its copied ``__qualname__`` would name the async member and the
            warning would fire on the loop thread, so write the deprecated sync member by hand.
    """
    if getattr(fn, "__pydmp_deprecated__", None) is not None:
        raise TypeError(f"{fn.__qualname__} is deprecated: write its sync member by hand")

    @functools.wraps(fn)
    def wrapper(self: SyncFacade[T], /, *args: P.args, **kwargs: P.kwargs) -> R:
        return self._runner.run(fn(self._target, *args, **kwargs))

    return wrapper


@final
class _SyncProperty[T, R]:
    """A read-only mirror of one attribute of the facade's target."""

    def __init__(self, getter: Callable[[T], R]) -> None:
        self._get: Callable[[T], R] = getter.__get__ if isinstance(getter, property) else getter
        self.__doc__ = getter.__doc__

    @overload
    def __get__(self, instance: None, owner: type[object]) -> Self: ...

    @overload
    def __get__(self, instance: SyncFacade[T], owner: type[object]) -> R: ...

    def __get__(self, instance: SyncFacade[T] | None, owner: type[object]) -> Self | R:
        if instance is None:
            return self
        return self._get(instance._target)  # noqa: SLF001 - the SyncFacade protocol's attribute

    def __set__(self, instance: object, value: object) -> None:
        """Refuse the write, as the mirrored property would.

        Raises:
            AttributeError: Always: the mirror is read-only.
        """
        raise AttributeError("read-only sync property")


def _sync_property[T, R](prop: Callable[[T], R]) -> _SyncProperty[T, R]:
    """Mirror a property (or a typed getter of a plain attribute) of the target, read without a loop hop.

    Only plain attribute reads and copy-on-write values may be mirrored: the read runs on the caller's
    thread, not on the facade's loop thread.

    Args:
        prop: The property, taken from its class (``DMPPanel.is_connected``), or a getter function.

    Returns:
        A read-only descriptor.
    """
    return _SyncProperty(prop)
