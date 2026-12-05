"""``PanelSupervisor``: keep a panel connected, with backoff, re-login after ``+V`` and availability.

The first :meth:`PanelSupervisor.start` connects once and raises on failure (it never retries). Once
connected, the keep-alive reports a lost connection; the supervisor then reconnects on its own task: at
once after the panel's ``+V`` on a session that lived at least the first backoff delay (idle expiry,
availability stays ``AVAILABLE``), otherwise after each :class:`Backoff` delay. A loss of the new
connection while the reconnect still runs (during ``resync`` or an availability callback) is not dropped:
it starts the next round. A wrong key or account (``-VC``, ``-VU``) is terminal (``AUTH_FAILED``);
``-VB``, ``-VA`` and every other error retry. :meth:`PanelSupervisor.stop` ends reconnecting, even when
called from a callback or ``resync``.
"""

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, Protocol, Self, final

from ..exceptions import (
    DMPAuthenticationError,
    DMPConnectionError,
    DMPError,
    DMPInvalidParameterError,
    DMPSessionExpiredError,
)
from ..model.types import Unsubscribe
from ..wire.codes import AuthFailure
from .keepalive import Clock, MonotonicClock, call_maybe_async

_LOGGER = logging.getLogger(__name__)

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
class PanelSupervisor:
    """Keep one panel connected and report its availability."""

    def __init__(
        self,
        panel: SupervisedPanel,
        credentials: PanelCredentials,
        *,
        backoff: Backoff | None = None,
        resync: Callable[[], Awaitable[None]] | None = None,
        clock: Clock | None = None,
    ) -> None:
        """Create a stopped supervisor.

        Args:
            panel: The panel to keep connected.
            credentials: Where and how to log in.
            backoff: Reconnect delays; default :class:`Backoff`.
            resync: Awaited after every reconnect (e.g. a status refresh); any exception from it, or a loss of
                the connection before it returns, counts as a failed attempt.
            clock: Time source for the backoff sleeps; default :class:`MonotonicClock`.
        """
        self._panel = panel
        self._credentials = credentials
        self._backoff = backoff or Backoff()
        self._resync = resync
        self._clock: Clock = clock or MonotonicClock()
        self._availability = Availability.STOPPED
        self._last_error: DMPError | None = None
        self._callbacks: list[AvailabilityCallback] = []
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._lost_again: Exception | None = None
        self._connected_at = 0.0

    @property
    def availability(self) -> Availability:
        """The current availability."""
        return self._availability

    @property
    def last_error(self) -> DMPError | None:
        """The error behind the current availability (``None`` when available or stopped)."""
        return self._last_error

    def on_availability_change(self, callback: AvailabilityCallback) -> Unsubscribe:
        """Call ``callback`` (sync or async) on every availability change; its errors are logged.

        Args:
            callback: Called with the new availability and the error behind it.

        Returns:
            A function that removes the callback.
        """
        self._callbacks.append(callback)

        def unsubscribe() -> None:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

        return unsubscribe

    async def start(self) -> None:
        """Connect once and start the keep-alive; a failure is raised, never retried.

        A reconnect still running is cancelled first; a failed start, or a :meth:`stop` while connecting,
        leaves the panel disconnected.

        Raises:
            DMPAuthenticationError: If the panel refuses the login (availability ``AUTH_FAILED`` for a wrong
                key or account, ``UNAVAILABLE`` otherwise).
            DMPConnectionError: If the connection fails (availability ``UNAVAILABLE``).
            DMPError: Any other panel error from ``connect`` (availability ``UNAVAILABLE``).
        """
        self._stopping = False
        await self._cancel_reconnect()
        self._lost_again = None
        try:
            await self._connect()
        except DMPError as exc:
            await self._panel.disconnect()
            await self._set(_failed(exc), exc)
            raise
        if self._stopping:  # stop() ran while connecting
            await self._panel.disconnect()
            return
        await self._set(Availability.AVAILABLE, None)

    async def stop(self) -> None:
        """Cancel any reconnect, disconnect and report ``STOPPED`` (idempotent; safe from a callback)."""
        self._stopping = True
        await self._cancel_reconnect()
        await self._panel.disconnect()
        await self._set(Availability.STOPPED, None)

    async def __aenter__(self) -> Self:
        """Start.

        Returns:
            The started supervisor.

        Raises:
            DMPError: As for :meth:`start`.
        """
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        """Stop."""
        await self.stop()

    def __repr__(self) -> str:
        """Host, account and availability only (never the key).

        Returns:
            The representation.
        """
        creds = self._credentials
        return f"<PanelSupervisor {creds.host} account {creds.account} {self._availability}>"

    async def _cancel_reconnect(self) -> None:
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.wait([task])

    async def _connect(self) -> None:
        creds = self._credentials
        await self._panel.connect(creds.host, creds.account, creds.remote_key)
        await self._panel.start_keepalive(on_disconnect=self._on_lost)
        self._connected_at = self._clock.monotonic()

    def _on_lost(self, error: Exception) -> None:
        """Keep-alive callback: it runs inside the keep-alive task, so it only spawns the reconnect.

        A loss reported while the reconnect still runs is the new connection's: it is kept for that task.
        """
        if self._stopping:
            return
        if self._task is not None and not self._task.done():
            self._lost_again = error
            return
        self._task = asyncio.create_task(self._reconnect(error), name="pydmp-supervisor-reconnect")

    async def _reconnect(self, error: Exception) -> None:
        lost: Exception | None = error
        while lost is not None and not self._stopping:
            lost = await self._recover(lost)

    async def _recover(self, error: Exception) -> Exception | None:
        """Reconnect after ``error``; return a loss of the new connection reported meanwhile, if any."""
        settled = self._clock.monotonic() - self._connected_at >= self._backoff.initial
        outcome: Availability | None = None
        if isinstance(error, DMPSessionExpiredError) and settled:
            _LOGGER.info("Panel session expired (+V); logging in again")
            outcome = await self._attempt()
        else:  # a +V right after a login is no idle expiry: back off, so a +V loop cannot spin
            await self._set(Availability.UNAVAILABLE, error if isinstance(error, DMPError) else None)
        delays = self._backoff.delays()
        while outcome is None and not self._stopping:
            await self._clock.sleep(next(delays))
            outcome = await self._attempt()
        lost, self._lost_again = self._lost_again, None
        return lost if outcome is Availability.AVAILABLE else None

    async def _attempt(self) -> Availability | None:
        """One reconnect attempt; the final availability, or ``None`` to try again."""
        self._lost_again = None
        try:
            await self._connect()
            await self._resync_checked()
        except DMPError as exc:
            await self._panel.disconnect()
            state = _failed(exc)
            await self._set(state, exc)
            return state if state is Availability.AUTH_FAILED else None
        _LOGGER.info("Panel reconnected")
        await self._set(Availability.AVAILABLE, None)
        return Availability.AVAILABLE

    async def _resync_checked(self) -> None:
        """Run ``resync``; fail the attempt on its error or on a loss of the new connection meanwhile.

        Raises:
            DMPError: From ``resync``, the reported loss, or ``DMPConnectionError`` for any other failure.
        """
        if self._resync is not None:
            try:
                await self._resync()
            except DMPError:
                raise
            except Exception as exc:  # task boundary (spec §5.4): consumer code must not end the reconnect
                _LOGGER.exception("Supervisor resync failed")
                raise DMPConnectionError(f"resync failed: {type(exc).__name__}") from exc
        lost = self._lost_again
        if not self._stopping and (lost is not None or not self._panel.is_connected):
            raise lost if isinstance(lost, DMPError) else DMPConnectionError("Connection lost during resync")

    async def _set(self, availability: Availability, error: DMPError | None) -> None:
        if self._stopping and availability is not Availability.STOPPED:  # stop() ran inside resync
            return
        self._last_error = error
        if availability is self._availability:
            return
        self._availability = availability
        for callback in list(self._callbacks):
            if self._availability is not availability:  # a callback stopped the supervisor: no stale news
                return
            try:
                await call_maybe_async(callback, availability, error)
            except Exception:  # task boundary (spec §5.4): a failing user callback is logged, never raised
                _LOGGER.exception("Availability callback failed")


def _failed(error: DMPError) -> Availability:
    terminal = isinstance(error, DMPAuthenticationError) and error.reason in TERMINAL
    return Availability.AUTH_FAILED if terminal else Availability.UNAVAILABLE
