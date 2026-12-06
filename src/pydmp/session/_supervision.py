"""Value types and availability reporting for :mod:`pydmp.session.supervisor` (re-exported there)."""

import logging
import math
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, Protocol, final

from ..exceptions import DMPAuthenticationError, DMPConnectionError, DMPError, DMPInvalidParameterError
from ..model.types import Unsubscribe
from ..wire.codes import AuthFailure
from .keepalive import call_maybe_async

_LOGGER = logging.getLogger("pydmp.session.supervisor")

TERMINAL: Final = frozenset({AuthFailure.WRONG_KEY, AuthFailure.ACCOUNT_MISMATCH})
"""Login refusals that retrying never fixes."""

type AvailabilityCallback = Callable[[Availability, DMPError | None], Awaitable[None] | None]
"""Called with the new availability and the error behind it (``None`` when available or stopped)."""


class Availability(StrEnum):
    """Whether the supervised panel can be used."""

    STOPPED = "stopped"
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    AUTH_FAILED = "auth_failed"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class PanelCredentials:
    """Where and how to log in; the key never appears in ``repr``.

    Attributes:
        host: Panel IP address or hostname.
        account: Panel account, 1-5 digits.
        remote_key: Remote key, at most 8 printable ASCII bytes.
    """

    host: str
    account: str
    remote_key: str = field(repr=False)


@final
@dataclass(frozen=True, slots=True)
class Backoff:
    """Reconnect delays: ``initial``, multiplied by ``factor`` after each failure, capped at ``maximum``.

    Attributes:
        initial: First delay in seconds (also how long a session must live before a ``+V`` re-logs in at once).
        maximum: Largest delay in seconds.
        factor: Growth factor per failed attempt.

    Raises:
        DMPInvalidParameterError: Unless ``0 < initial <= maximum`` and ``factor >= 1``, all finite (a zero or
            shrinking delay would send ``!V2`` as fast as connections fail).
    """

    initial: float = 10.0
    maximum: float = 300.0
    factor: float = 2.0

    def __post_init__(self) -> None:
        """Reject delays that never back off."""
        finite = all(math.isfinite(value) for value in (self.initial, self.maximum, self.factor))
        if not (finite and 0 < self.initial <= self.maximum and self.factor >= 1):
            raise DMPInvalidParameterError("backoff: need finite 0 < initial <= maximum and factor >= 1")

    def delays(self) -> Iterator[float]:
        """Yield the delays forever: 10, 20, 40, 80, 160, 300, 300, … with the defaults.

        Yields:
            The next delay in seconds.
        """
        delay = self.initial
        while True:
            yield min(delay, self.maximum)
            delay *= self.factor


class SupervisedPanel(Protocol):
    """What the supervisor needs from a panel (``DMPPanel`` satisfies it)."""

    @property
    def is_connected(self) -> bool:
        """Whether the panel is connected."""
        ...

    async def connect(self, host: str, account: str, remote_key: str) -> None:
        """Connect and log in."""
        ...

    async def disconnect(self) -> None:
        """Disconnect (safe when not connected)."""
        ...

    async def start_keepalive(
        self, interval: float = ..., on_disconnect: Callable[[Exception], Awaitable[None] | None] | None = ...
    ) -> None:
        """Start the keep-alive; ``on_disconnect`` is called once after the connection is lost."""
        ...


@final
class AvailabilityReporter:
    """The current availability, the error behind it, and the callbacks told about each change."""

    def __init__(self) -> None:
        """Start ``STOPPED`` with no error and no callbacks."""
        self.availability = Availability.STOPPED
        self.last_error: DMPError | None = None
        self._callbacks: list[AvailabilityCallback] = []

    def subscribe(self, callback: AvailabilityCallback) -> Unsubscribe:
        """Add ``callback``; return a function that removes it."""
        self._callbacks.append(callback)

        def unsubscribe() -> None:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

        return unsubscribe

    async def report(self, availability: Availability, error: DMPError | None) -> None:
        """Record ``error``; on a change, call each callback until one changes the availability again."""
        self.last_error = error
        if availability is self.availability:
            return
        self.availability = availability
        for callback in list(self._callbacks):
            if self.availability is not availability:  # a callback stopped the supervisor: no stale news
                return
            try:
                await call_maybe_async(callback, availability, error)
            except Exception:  # task boundary (spec §5.4): a failing user callback is logged, never raised
                _LOGGER.exception("Availability callback failed")


def failed_availability(error: DMPError) -> Availability:
    """``AUTH_FAILED`` for a terminal login refusal, else ``UNAVAILABLE``."""
    terminal = isinstance(error, DMPAuthenticationError) and error.reason in TERMINAL
    return Availability.AUTH_FAILED if terminal else Availability.UNAVAILABLE


async def run_resync(resync: Callable[[], Awaitable[object]]) -> None:
    """Await the consumer's ``resync``, ignoring its result; a non-panel exception from it fails the attempt.

    Raises:
        DMPError: From ``resync``, or ``DMPConnectionError`` for any other exception it raised.
    """
    try:
        await resync()
    except DMPError:
        raise
    except Exception as exc:  # task boundary (spec §5.4): consumer code must not end the reconnect
        _LOGGER.exception("Supervisor resync failed")
        raise DMPConnectionError(f"resync failed: {type(exc).__name__}") from exc
