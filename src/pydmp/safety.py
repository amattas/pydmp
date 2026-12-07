"""Safety tiers (D3, D3a): the ``@hazardous`` opt-in gate, the ``@sensitive`` log scope and their readers.

A hazardous method runs only on an object built with ``allow_hazardous=True``; otherwise it raises
:class:`~pydmp.exceptions.DMPHazardousDisabledError` before it validates an argument or sends a byte.
``Session.request`` refuses a ``Tier.HAZARDOUS`` request on its own as well, so a forgotten decorator
still cannot send. A sensitive method returns secrets; while it runs, the session logs frames by root and
length only. Both marks survive ``functools.wraps``, so a sync facade member carries them too.
"""

import functools
import inspect
from collections.abc import Callable, Coroutine, Iterator
from dataclasses import dataclass
from typing import Concatenate, Final, Protocol

from ._log import sensitive_scope
from .exceptions import DMPHazardousDisabledError
from .wire.spec import CommandSpec, Tier

__all__ = [
    "HazardGate",
    "Method",
    "Tier",
    "TieredMember",
    "hazardous",
    "is_sensitive",
    "iter_tiered",
    "refuse_unless_allowed",
    "sensitive",
    "tier_of",
]
# The marks, in the wrapper's __dict__ (functools.wraps copies them onto sync facade members).
_TIER_MARK: Final = "__pydmp_tier__"
_SPEC_MARK: Final = "__pydmp_spec__"
_SENSITIVE_MARK: Final = "__pydmp_sensitive__"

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

        gated.__dict__.update({_TIER_MARK: Tier.HAZARDOUS, _SPEC_MARK: spec})
        return gated

    return decorate


def sensitive[**P, R](fn: Callable[P, Coroutine[object, object, R]]) -> Callable[P, Coroutine[object, object, R]]:
    """Mark an ``async`` function whose result carries secrets, and run it inside the sensitive log scope.

    While it runs, every frame its task sends, and that frame's reply, is logged by direction, command
    root and length only (:func:`pydmp._log.sensitive_scope`). It never blocks the call.

    Args:
        fn: The function (typically a method).

    Returns:
        The wrapped function.
    """

    @functools.wraps(fn)
    async def scoped(*args: P.args, **kwargs: P.kwargs) -> R:
        with sensitive_scope():
            return await fn(*args, **kwargs)

    scoped.__dict__[_SENSITIVE_MARK] = True
    return scoped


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
    tier = getattr(_unwrap(member), _TIER_MARK, Tier.NORMAL)
    return tier if isinstance(tier, Tier) else Tier.NORMAL


def is_sensitive(member: object) -> bool:
    """Return whether a class member is marked ``@sensitive``.

    Args:
        member: A function, a sync facade member, or a ``staticmethod``/``classmethod``/``property``.

    Returns:
        True for an ``@sensitive`` member.
    """
    return getattr(_unwrap(member), _SENSITIVE_MARK, False) is True


@dataclass(frozen=True, slots=True, kw_only=True)
class TieredMember:
    """One public class member that is hazardous or sensitive.

    Attributes:
        name: The member's name.
        tier: Its tier.
        spec: The spec a hazardous member sends; ``None`` for a sensitive-only member.
        sensitive: Whether its result carries secrets.
    """

    name: str
    tier: Tier
    spec: CommandSpec | None
    sensitive: bool


def iter_tiered(cls: type[object]) -> Iterator[TieredMember]:
    """Yield the public members of ``cls`` (inherited ones included) that are ``@hazardous`` or ``@sensitive``.

    Members are read with ``inspect.getattr_static`` (no descriptor runs), in name order; a
    ``staticmethod``, ``classmethod`` or ``property`` is judged by its function.

    Args:
        cls: The class to scan, e.g. ``DMPPanel`` or ``DMPPanelSync``.

    Yields:
        One entry per marked member.
    """
    for name in sorted(dir(cls)):
        if name.startswith("_"):
            continue
        member = _unwrap(inspect.getattr_static(cls, name))
        tier, secret = tier_of(member), is_sensitive(member)
        if tier is Tier.HAZARDOUS or secret:
            spec = getattr(member, _SPEC_MARK, None)
            yield TieredMember(
                name=name, tier=tier, spec=spec if isinstance(spec, CommandSpec) else None, sensitive=secret
            )
