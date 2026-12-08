"""``PanelSupervisor``: keep a panel connected, with backoff, re-login after ``+V`` and availability.

:meth:`PanelSupervisor.start` connects once and raises on failure (never retried). A connection the keep-alive
reports lost is reconnected on the supervisor's own task: at once after a ``+V`` on a session that lived at least
the first backoff delay (idle expiry; availability stays ``AVAILABLE``), else after each :class:`Backoff` delay.
A loss of the new connection while the reconnect still runs (``resync``, a callback) starts the next round.
``-VC``/``-VU`` are terminal (``AUTH_FAILED``); every other error retries. :meth:`PanelSupervisor.stop` ends
reconnecting, even from a callback or ``resync``. A reconnect's login and ``resync`` already running are given
up to :data:`ATTEMPT_WAIT_SECONDS` to finish first, so a login the panel accepted is logged out with ``!V0``
instead of held until its idle expiry; one still running then (a ``resync`` that never returns) is cancelled.
A cancel that lands while a request is on the wire closes that socket without ``!V0``; one that lands in
consumer code leaves the session open, and ``stop()`` logs it out with ``!V0``. A ``resync`` that ignores the
cancel is abandoned after another :data:`ATTEMPT_WAIT_SECONDS`: ``stop()`` still disconnects and reports
``STOPPED``, and nothing is reported when that ``resync`` ends. :meth:`PanelSupervisor.start` waits the same way.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Final, Self, final

from ..exceptions import DMPConnectionError, DMPError, DMPSessionExpiredError
from ..model.types import Unsubscribe
from ._supervision import (
    TERMINAL,
    Availability,
    AvailabilityCallback,
    AvailabilityReporter,
    Backoff,
    PanelCredentials,
    SupervisedPanel,
    failed_availability,
    run_resync,
)
from .keepalive import Clock, MonotonicClock

__all__ = [
    "TERMINAL",
    "Availability",
    "AvailabilityCallback",
    "Backoff",
    "PanelCredentials",
    "PanelSupervisor",
    "SupervisedPanel",
]

_LOGGER = logging.getLogger(__name__)

ATTEMPT_WAIT_SECONDS: Final = 3 * 10.0
"""How long ``stop()``/``start()`` wait for a running reconnect attempt before cancelling it.

Three waits at the default 10 s connection and reply timeout of ``DMPPanel``: the connect, the ``!V2`` login and
one ``resync`` request. A ``resync`` that takes longer is cancelled: if a request is on the wire then, its
socket is closed without ``!V0``; otherwise the session stays open for ``stop()`` to log out with ``!V0``.
"""


@final
class PanelSupervisor:
    """Keep one panel connected and report its availability."""

    def __init__(
        self,
        panel: SupervisedPanel,
        credentials: PanelCredentials,
        *,
        backoff: Backoff | None = None,
        resync: Callable[[], Awaitable[object]] | None = None,
        clock: Clock | None = None,
    ) -> None:
        """Create a stopped supervisor.

        Args:
            panel: The panel to keep connected.
            credentials: Where and how to log in.
            backoff: Reconnect delays; default :class:`Backoff`.
            resync: Awaited after every reconnect (e.g. ``panel.refresh``; its result is ignored); any exception
                from it, or a loss of the connection before it returns, counts as a failed attempt.
            clock: Time source for the backoff sleeps; default :class:`MonotonicClock`.
        """
        self._panel = panel
        self._credentials = credentials
        self._backoff = backoff or Backoff()
        self._resync = resync
        self._clock: Clock = clock or MonotonicClock()
        self._reporter = AvailabilityReporter()
        self._task: asyncio.Task[None] | None = None
        self._attempting: asyncio.Future[None] | None = None  # a reconnect's login and resync, run to the end
        self._stopping = self._restarting = False
        self._lost_again: Exception | None = None
        self._connected_at = 0.0

    @property
    def availability(self) -> Availability:
        """The current availability."""
        return self._reporter.availability

    @property
    def last_error(self) -> DMPError | None:
        """The error behind the current availability (``None`` when available or stopped)."""
        return self._reporter.last_error

    def on_availability_change(self, callback: AvailabilityCallback) -> Unsubscribe:
        """Call ``callback`` (sync or async) on every availability change; its errors are logged.

        Args:
            callback: Called with the new availability and the error behind it.

        Returns:
            A function that removes the callback.
        """
        return self._reporter.subscribe(callback)

    async def start(self) -> None:
        """Connect once and start the keep-alive; a failure is raised, never retried.

        A reconnect still running is cancelled first (its login and ``resync``, if running, get up to
        :data:`ATTEMPT_WAIT_SECONDS` to finish, as for :meth:`stop`); a failed
        start, or a :meth:`stop` while connecting, leaves the panel disconnected.

        Raises:
            DMPAuthenticationError: If the panel refuses the login (availability ``AUTH_FAILED`` for a wrong
                key or account, ``UNAVAILABLE`` otherwise).
            DMPConnectionError: If the connection fails (availability ``UNAVAILABLE``).
            DMPError: Any other panel error from ``connect`` (availability ``UNAVAILABLE``).
        """
        self._stopping, self._restarting = False, True  # mute the loss the cancelled reconnect's keep-alive reports
        await self._cancel_reconnect()
        if not self._panel.is_connected:  # stops (and waits for) that keep-alive before connecting again
            await self._panel.disconnect()
        self._restarting, self._lost_again = False, None
        try:
            await self._connect()
        except DMPError as exc:
            await self._panel.disconnect()
            await self._set(failed_availability(exc), exc)
            raise
        if self._stopping:  # stop() ran while connecting
            await self._panel.disconnect()
            return
        await self._set(Availability.AVAILABLE, None)

    async def stop(self) -> None:
        """Cancel any reconnect, disconnect and report ``STOPPED`` (idempotent; safe from a callback).

        A reconnect that is logging in or resyncing is given up to :data:`ATTEMPT_WAIT_SECONDS` to finish
        first: cancelling it would close the socket after a login the panel accepted, with no ``!V0``, and the
        panel would hold that login until its idle expiry. One still running after that is cancelled; if the
        cancel lands while a request is on the wire, that socket closes without ``!V0``, otherwise the
        session stays open and is logged out with ``!V0`` here. A ``resync`` that ignores the cancel is
        abandoned after another :data:`ATTEMPT_WAIT_SECONDS` and may still be running when this returns.
        """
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
        return f"<PanelSupervisor {creds.host} account {creds.account} {self.availability}>"

    async def _cancel_reconnect(self) -> None:
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.wait([task])
        attempt = self._attempting
        if attempt is None or attempt is asyncio.current_task():
            return
        done, _ = await asyncio.wait([attempt], timeout=ATTEMPT_WAIT_SECONDS)
        if not done:
            _LOGGER.warning("Reconnect attempt still running after %.1f s; cancelling it", ATTEMPT_WAIT_SECONDS)
            attempt.cancel()
            await asyncio.wait([attempt], timeout=ATTEMPT_WAIT_SECONDS)
        if attempt.done() and not attempt.cancelled():
            attempt.exception()  # retrieved: its outcome is superseded by the cancel

    async def _connect(self) -> None:
        creds = self._credentials
        await self._panel.connect(creds.host, creds.account, creds.remote_key)
        await self._panel.start_keepalive(on_disconnect=self._on_lost)
        self._connected_at = self._clock.monotonic()

    def _on_lost(self, error: Exception) -> None:
        """Keep-alive callback (in its task: only spawn); a loss during a running reconnect is kept for it."""
        if self._stopping or self._restarting:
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
        self._attempting = asyncio.ensure_future(self._login_and_resync())
        try:
            await asyncio.shield(self._attempting)  # a stop() or start() waits for it instead of cancelling it
        except DMPError as exc:
            await self._panel.disconnect()
            state = failed_availability(exc)
            await self._set(state, exc)
            return state if state is Availability.AUTH_FAILED else None
        _LOGGER.info("Panel reconnected")
        await self._set(Availability.AVAILABLE, None)
        return Availability.AVAILABLE

    async def _login_and_resync(self) -> None:
        await self._connect()
        await self._resync_checked()

    async def _resync_checked(self) -> None:
        """Run ``resync``; fail the attempt on its error or on a loss of the new connection meanwhile.

        Raises:
            DMPError: From ``resync``, the reported loss, or ``DMPConnectionError`` for any other failure.
        """
        if self._resync is not None:
            await run_resync(self._resync)
        lost = self._lost_again
        if not self._stopping and (lost is not None or not self._panel.is_connected):
            raise lost if isinstance(lost, DMPError) else DMPConnectionError("Connection lost during resync")

    async def _set(self, availability: Availability, error: DMPError | None) -> None:
        if not self._stopping or availability is Availability.STOPPED:  # else stop() ran inside resync
            await self._reporter.report(availability, error)
