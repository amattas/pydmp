"""Status-server attachment: apply Serial 3 events to the panel's zones and areas, refresh users on ``Zu``."""

import asyncio
import logging
from typing import Final, Protocol

from ..const.events import DMPEventType
from ..events.apply import apply_event
from ..events.model import EventCallback, ParsedEvent, account_matches
from ..model.types import Unsubscribe
from ..session.keepalive import Clock, MonotonicClock
from ..session.transport import DEFAULT_PORT
from .core import _PanelCore

_LOGGER = logging.getLogger(__name__)

USER_REFRESH_INTERVAL: Final = 60.0
"""Shortest time between two user-cache refreshes triggered by ``Zu`` events, in seconds."""


class EventSource(Protocol):
    """A Serial 3 listener the panel can subscribe to (``DMPStatusServer`` or ``DMPStatusServerSync``)."""

    def subscribe(self, callback: EventCallback) -> Unsubscribe:
        """Call ``callback`` with every dispatched event; return a function that stops it."""
        ...


def _log_refresh_failure(task: "asyncio.Task[None]") -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        _LOGGER.warning("User cache refresh after a user-code change failed: %s", type(error).__name__)


class EventsMixin(_PanelCore):
    """Status-server attachment and :meth:`apply_event`."""

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0, *, allow_hazardous: bool = False) -> None:
        """Initialize panel.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
            allow_hazardous: Allow hazardous commands (docs/guide/safety.md).
        """
        super().__init__(port, timeout, allow_hazardous=allow_hazardous)
        # Per listener: the token its deliveries carry (a delivery queued before a detach is dropped) and the
        # function that unsubscribes it.
        self._status_subscriptions: dict[EventSource, tuple[object, Unsubscribe]] = {}
        self._event_clock: Clock = MonotonicClock()
        self._user_refresh: asyncio.Task[None] | None = None
        self._user_refresh_again = False
        self._user_refresh_waiting = False  # the refresh task sleeps for its window (no request on the wire)
        self._last_user_refresh: float | None = None

    def apply_event(self, event: ParsedEvent, *, include_replays: bool = False) -> bool:
        """Update the zone or area an event names (see :func:`pydmp.events.apply.apply_event`).

        No account filtering is done here: check ``account_matches(event.account, account)`` first when the
        event may come from another panel. Call on the panel's event loop.

        Args:
            event: The event.
            include_replays: Also apply events the panel re-sent late (``is_replay``).

        Returns:
            Whether a zone's or area's state changed.
        """
        return apply_event(self._registry, event, include_replays=include_replays)

    def attach_status_server(self, server: EventSource) -> None:
        """Apply every event of a Serial 3 listener to this panel (attaching the same listener twice is a no-op).

        Each event is handed to this panel's event loop, wherever the listener runs (a ``DMPStatusServerSync``
        on its own thread, or a ``DMPStatusServer`` on this loop). Events whose account is not the account of
        this panel's last successful :meth:`connect` are ignored (all of them before the first one); events keep
        being applied while the command session is down, since Serial 3 is the panel's own connection.
        Otherwise :meth:`apply_event` updates the zones and areas, and a user-code change (``Zu``) refreshes an
        already-loaded user cache, at most once a minute.

        Args:
            server: The listener.

        Raises:
            RuntimeError: If called outside a running event loop.
        """
        if server in self._status_subscriptions:
            return
        loop = asyncio.get_running_loop()
        token = object()

        def deliver(event: ParsedEvent) -> None:
            try:
                loop.call_soon_threadsafe(self._on_status_event, server, token, event)
            except RuntimeError:  # the panel's loop is closed (call_soon_threadsafe refuses)
                _LOGGER.debug("Serial 3 event dropped: the panel's event loop is closed")

        self._status_subscriptions[server] = (token, server.subscribe(deliver))

    def detach_status_server(self, server: EventSource) -> None:
        """Stop applying a listener's events (a listener that is not attached is ignored).

        An event the listener handed over before the detach and not yet applied is dropped. Detaching the last
        listener also cancels a ``Zu`` user refresh still waiting for its window. One whose
        ``?P=`` request is already on the wire finishes (cancelling a sent request would close the session),
        but no trailing refresh follows it.

        Args:
            server: The listener.
        """
        if (subscription := self._status_subscriptions.pop(server, None)) is not None:
            subscription[1]()
        if not self._status_subscriptions:
            self._cancel_user_refresh(in_flight=False)

    def _detach(self) -> None:
        """Cancel a pending ``Zu`` user refresh, then forget the session (``disconnect`` or a lost keep-alive)."""
        self._cancel_user_refresh(in_flight=True)
        super()._detach()

    def _cancel_user_refresh(self, *, in_flight: bool) -> None:
        """Drop a trailing refresh; cancel the task if it waits for its window, or anyway when ``in_flight``."""
        self._user_refresh_again = False
        task = self._user_refresh
        if task is not None and (in_flight or self._user_refresh_waiting):
            self._user_refresh = None
            task.cancel()

    def _on_status_event(self, server: EventSource, token: object, event: ParsedEvent) -> None:
        if (subscription := self._status_subscriptions.get(server)) is None or subscription[0] is not token:
            return  # queued before the listener was detached
        if not account_matches(event.account, self._login_account or ""):
            _LOGGER.debug("Serial 3 event for account %s ignored: not this panel's", event.account)
            return
        self.apply_event(event)
        if event.category is DMPEventType.USER_CODES and self._user_cache_loaded:
            self._schedule_user_refresh()

    def _schedule_user_refresh(self) -> None:
        """Refresh the user cache now, or once the window since the last refresh ends (coalesced)."""
        if self._user_refresh is not None and not self._user_refresh.done():
            self._user_refresh_again = True
            return
        self._user_refresh = asyncio.create_task(self._refresh_users_paced(), name="pydmp-user-refresh")
        self._user_refresh.add_done_callback(_log_refresh_failure)

    async def _refresh_users_paced(self) -> None:
        while True:
            if self._last_user_refresh is not None:
                wait = self._last_user_refresh + USER_REFRESH_INTERVAL - self._event_clock.monotonic()
                if wait > 0:
                    self._user_refresh_waiting = True
                    try:
                        await self._event_clock.sleep(wait)
                    finally:
                        self._user_refresh_waiting = False
            self._user_refresh_again = False
            self._last_user_refresh = self._event_clock.monotonic()
            await self._refresh_user_cache()
            if not self._user_refresh_again:
                return
