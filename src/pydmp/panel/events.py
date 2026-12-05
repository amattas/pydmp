"""Status-server attachment: refresh the user-code cache when the panel reports a user-code change."""

import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from ..const.events import DMPEventType
from ..session.transport import DEFAULT_PORT
from ..status_parser import parse_s3_message
from ..status_server import S3Message
from .users import UsersMixin

_LOGGER = logging.getLogger(__name__)

type EventCallback = Callable[[S3Message], Awaitable[None]]


class EventSource(Protocol):
    """A Serial 3 listener the panel can subscribe to (``DMPStatusServer``)."""

    def register_callback(self, cb: EventCallback) -> None:
        """Call ``cb`` with every message received."""

    def remove_callback(self, cb: EventCallback) -> None:
        """Stop calling ``cb``."""


class EventsMixin(UsersMixin):
    """Status-server attachment."""

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0) -> None:
        """Initialize panel.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
        """
        super().__init__(port, timeout)
        self._status_callbacks: dict[EventSource, EventCallback] = {}

    def attach_status_server(self, server: EventSource) -> None:
        """Attach a DMPStatusServer to auto-refresh user cache on Zu events.

        When the server receives a User Codes (Zu) event, the panel refreshes its user cache in the
        background. Call detach_status_server to remove.

        Args:
            server: The listener; attaching the same one twice is a no-op.
        """
        if server in self._status_callbacks:
            return

        async def _on_event(msg: S3Message) -> None:
            try:
                if parse_s3_message(msg).category is DMPEventType.USER_CODES:
                    await self._refresh_user_cache()
            except Exception as e:  # noqa: BLE001 - a listener callback must never raise into the server
                _LOGGER.debug("Status server callback error: %s", e)

        self._status_callbacks[server] = _on_event
        try:
            server.register_callback(_on_event)
        except Exception as e:  # noqa: BLE001 - 1.x contract: a failing listener never breaks the panel
            _LOGGER.debug("Failed to register status callback: %s", e)

    def detach_status_server(self, server: EventSource) -> None:
        """Detach a previously attached DMPStatusServer (unknown servers are ignored).

        Args:
            server: The listener.
        """
        cb = self._status_callbacks.pop(server, None)
        if cb is None:
            return
        try:
            server.remove_callback(cb)
        except Exception as e:  # noqa: BLE001 - 1.x contract: a failing listener never breaks the panel
            _LOGGER.debug("Failed to remove status callback: %s", e)
