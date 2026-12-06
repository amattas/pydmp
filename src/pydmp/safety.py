"""Safety tiers (D3, D3a): the ``@hazardous`` opt-in gate and its reader.

A hazardous method runs only on an object built with ``allow_hazardous=True``; otherwise it raises
:class:`~pydmp.exceptions.DMPHazardousDisabledError` before it validates an argument or sends a byte.
``Session.request`` refuses a ``Tier.HAZARDOUS`` request on its own as well, so a forgotten decorator
still cannot send. The mark survives ``functools.wraps``, so a sync facade member carries it too.
"""

import functools
from collections.abc import Callable, Coroutine
from typing import Concatenate, Final, Protocol

from .exceptions import DMPHazardousDisabledError
from .wire.spec import CommandSpec, Tier

TIER_MARK: Final = "__pydmp_tier__"
"""Attribute holding a hazardous method's tier."""
SPEC_MARK: Final = "__pydmp_spec__"
"""Attribute holding the spec a hazardous method sends."""

type Method[S, **P, R] = Callable[Concatenate[S, P], Coroutine[object, object, R]]
"""An ``async def`` method: ``self`` of type ``S``, parameters ``P``, result ``R``."""


class HazardGate(Protocol):
    """An object whose hazardous methods run only when it was built with ``allow_hazardous=True``."""

    @property
    def allow_hazardous(self) -> bool:
        """Whether hazardous commands may be sent."""
        ...


def hazardous[S: HazardGate, **P, R](spec: CommandSpec) -> Callable[[Method[S, P, R]], Method[S, P, R]]:
    """Mark an ``async`` method as sending the hazardous command ``spec`` and gate it on ``allow_hazardous``.

    The wrapper's first statement checks ``self.allow_hazardous``: when it is false the call raises before
    argument validation, connection checks or any I/O.

    Args:
        spec: The registry spec the method sends; its tier must be ``Tier.HAZARDOUS``.

    Returns:
        The decorator.

    Raises:
        TypeError: At decoration, if ``spec`` is not ``Tier.HAZARDOUS`` (a mis-tiered spec fails at import).
        DMPHazardousDisabledError: From the decorated method, when ``self.allow_hazardous`` is false.
    """
    if spec.tier is not Tier.HAZARDOUS:
        raise TypeError(f"@hazardous needs a Tier.HAZARDOUS spec; {spec.name} is Tier.{spec.tier.name}")

    def decorate(fn: Method[S, P, R]) -> Method[S, P, R]:
        @functools.wraps(fn)
        async def gated(self: S, /, *args: P.args, **kwargs: P.kwargs) -> R:
            refuse_unless_allowed(spec, allowed=self.allow_hazardous)
            return await fn(self, *args, **kwargs)

        gated.__dict__.update({TIER_MARK: Tier.HAZARDOUS, SPEC_MARK: spec})
        return gated

    return decorate


def refuse_unless_allowed(spec: CommandSpec, *, allowed: bool) -> None:
    """Check that a request built from ``spec`` may be sent (the one hazardous-refusal raise site).

    Args:
        spec: The spec about to be sent.
        allowed: The caller's ``allow_hazardous``.

    Raises:
        DMPHazardousDisabledError: If ``spec`` is ``Tier.HAZARDOUS`` and ``allowed`` is false.
    """
    if spec.tier is Tier.HAZARDOUS and not allowed:
        raise DMPHazardousDisabledError(spec.name)


def _unwrap(member: object) -> object:
    """The function behind a ``staticmethod``, ``classmethod`` or ``property`` (its getter); else ``member``."""
    if isinstance(member, staticmethod | classmethod):
        return member.__func__
    if isinstance(member, property):
        return member.fget
    return member


def tier_of(member: object) -> Tier:
    """Return the tier a class member is marked with.

    Args:
        member: A function, a sync facade member, or a ``staticmethod``/``classmethod``/``property``.

    Returns:
        ``Tier.HAZARDOUS`` for an ``@hazardous`` member, ``Tier.NORMAL`` for anything unmarked.
    """
    tier = getattr(_unwrap(member), TIER_MARK, Tier.NORMAL)
    return tier if isinstance(tier, Tier) else Tier.NORMAL
