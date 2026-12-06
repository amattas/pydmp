"""Safety tiers (D3, D3a): the ``@hazardous`` opt-in gate."""

from collections.abc import Callable, Coroutine
from typing import Concatenate, Protocol

from .wire.spec import CommandSpec

type Method[S, **P, R] = Callable[Concatenate[S, P], Coroutine[object, object, R]]
"""An ``async def`` method: ``self`` of type ``S``, parameters ``P``, result ``R``."""


class HazardGate(Protocol):
    """An object whose hazardous methods run only when it was built with ``allow_hazardous=True``."""

    @property
    def allow_hazardous(self) -> bool:
        """Whether hazardous commands may be sent."""
        ...


def hazardous[S: HazardGate, **P, R](spec: CommandSpec) -> Callable[[Method[S, P, R]], Method[S, P, R]]:
    """Mark a method as sending the hazardous command ``spec`` (stub: not enforced yet)."""
    del spec

    def decorate(fn: Method[S, P, R]) -> Method[S, P, R]:
        return fn

    return decorate
