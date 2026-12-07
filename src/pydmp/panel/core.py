"""Panel core: connection, login, keep-alive and the active-connection guard."""

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Self

from ..crypto import DMPCrypto
from ..exceptions import (
    DMPCommandError,
    DMPConnectionError,
    DMPError,
    DMPInvalidParameterError,
    DMPProtocolError,
)
from ..session._outcome import error_for
from ..session.session import Session
from ..session.transport import DEFAULT_PORT
from ..wire import registry
from ..wire.replies import SessionClosed
from ..wire.spec import Request

if TYPE_CHECKING:
    from ..entities import Area, Output, Zone
    from .events import EventCallback, EventSource

_LOGGER = logging.getLogger(__name__)

# Active connection guard: one connection per (host, port, account)
_ACTIVE_CONNECTIONS: set[tuple[str, int, str]] = set()

type DisconnectCallback = Callable[[Exception], Awaitable[None] | None]
"""Called with the keep-alive error after the panel has been disconnected."""


class _PanelCore:
    """Connection state shared by the panel mixins."""

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0) -> None:
        """Initialize panel.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
        """
        self.port = port
        self.timeout = timeout
        self._session: Session | None = None
        self._crypto: DMPCrypto | None = None
        self._active_key: tuple[str, int, str] | None = None
        self._areas: dict[int, Area] = {}
        self._zones: dict[int, Zone] = {}
        self._outputs: dict[int, Output] = {}
        self._keepalive_task: asyncio.Task[None] | None = None
        self._keepalive_interval: float = 10.0
        self._user_cache_lock = asyncio.Lock()
        self._status_callbacks: dict[EventSource, EventCallback] = {}

    async def _refresh_user_cache(self) -> None:
        """Refresh the user-code cache (``UsersMixin`` implements it)."""
        raise NotImplementedError

    @property
    def is_connected(self) -> bool:
        """Check if connected to panel."""
        return self._session is not None and self._session.is_connected

    async def connect(self, host: str, account: str, remote_key: str) -> None:
        """Connect to panel and log in.

        A login refusal (``-VC``, ``-VA``, ``-VB``, ``-VU``) is not detected yet: the session stays open,
        as in 1.x. A reply that is not a login reply (``--``, ``+V``, an undecodable banner) fails the
        connect and closes the connection.

        Args:
            host: Panel IP address or hostname
            account: Panel account, 1-5 digits
            remote_key: Remote key for authentication

        Raises:
            DMPConnectionError: If the connection fails, the login reply is not a login reply (the decoded
                error is the ``__cause__``; ``+V`` raises ``DMPSessionExpiredError``), or another live panel
                instance holds the same host, port and account.
            DMPInvalidParameterError: If the account is not 1-99999 (1-5 digits) or the remote key is not
                at most 8 printable ASCII bytes (before any I/O).
            DMPTimeoutError: If the connection attempt times out
        """
        if self.is_connected:
            _LOGGER.warning("Already connected")
            return
        session, crypto = Session(account=account), _credentials(account, remote_key)
        await self.stop_keepalive()  # a keep-alive of a dropped session must not tick into the new one
        _LOGGER.info("Connecting to panel at %s:%s", host, self.port)
        # An entry left behind by this same instance (e.g. after an unexpected socket drop) must not block
        # its own reconnect; only a registration owned by a different live instance is rejected.
        key = (host, self.port, account)
        if key in _ACTIVE_CONNECTIONS and key != self._active_key:
            raise DMPConnectionError(
                f"Active connection already exists for {host}:{self.port} account {account}. "
                "Only one connection is allowed."
            )
        self._session = session
        try:
            await self._open_and_login(session, host, remote_key)
        except BaseException:
            # Never leave a half-open, not-logged-in session behind: a retry must log in again.
            if self._session is session:
                self._session = None
            await session.close()
            raise
        self._crypto = crypto
        _ACTIVE_CONNECTIONS.add(key)
        self._active_key = key
        _LOGGER.info("Panel connected")

    async def _open_and_login(self, session: Session, host: str, remote_key: str) -> None:
        """Open ``session`` and log in; a reply that is not a login reply is a failed connection.

        Raises:
            DMPConnectionError: If the connection or the login fails (a reply that is not a login reply
                is chained as the cause), or ``disconnect()`` ran meanwhile.
            DMPTimeoutError: If the connection attempt or the login reply times out.
        """
        await session.open(host, self.port, timeout=self.timeout)
        self._check_current(session)  # a disconnect() during the open: never send !V2
        _LOGGER.info("Authenticating panel session")
        try:
            await session.login(remote_key)
        except (DMPCommandError, DMPProtocolError) as exc:
            raise DMPConnectionError(f"Panel login failed: {exc}") from exc
        self._check_current(session)

    def _check_current(self, session: Session) -> None:
        """Fail a connect whose ``session`` was swapped out by ``disconnect()``.

        Raises:
            DMPConnectionError: If ``session`` is no longer the panel's session.
        """
        if self._session is not session:
            raise DMPConnectionError("Disconnected while connecting")

    async def disconnect(self) -> None:
        """Disconnect from panel.

        Always releases the active-connection registration and clears state, even when the connection has
        already dropped or the call is cancelled during the logout, so a later ``connect()`` can succeed.
        State and registration are released before the first await, so a ``connect()`` that lands while
        the old session logs out keeps its own.
        """
        if self._session is None and self._active_key is None:
            return
        _LOGGER.info("Disconnecting from panel")
        task, self._keepalive_task = self._keepalive_task, None
        session, self._session, self._crypto = self._session, None, None
        if self._active_key is not None:
            _ACTIVE_CONNECTIONS.discard(self._active_key)
            self._active_key = None
        try:
            await _cancel(task)
            if session is not None and session.is_connected:
                try:
                    await session.logout()
                except DMPError as e:
                    _LOGGER.debug("Panel disconnect send failed: %s", e)
        finally:
            if session is not None:
                await session.close()

    async def start_keepalive(self, interval: float = 10.0, on_disconnect: DisconnectCallback | None = None) -> None:
        """Start periodic keep-alive (``!H``) while connected.

        If a keep-alive send fails, including because another request closed the session in between, the
        panel is disconnected (so ``is_connected`` becomes False and the active-connection guard is
        released), ``on_disconnect`` is invoked with the exception, and the loop ends.

        Args:
            interval: Seconds between keep-alive messages (default 10, at least 1)
            on_disconnect: Optional sync or async callback called with the send error after the panel has
                been disconnected. Exceptions raised by the callback are logged and swallowed.

        Raises:
            DMPConnectionError: If not connected.
        """
        session = self._require_session()
        await self.stop_keepalive()
        self._keepalive_interval = max(1.0, float(interval))
        self._keepalive_task = asyncio.create_task(self._keepalive_loop(session, on_disconnect))

    async def _keepalive_loop(self, session: Session, on_disconnect: DisconnectCallback | None) -> None:
        _LOGGER.debug("Keep-alive loop started (%.1fs)", self._keepalive_interval)
        keep_alive = registry.KEEP_ALIVE.build()
        try:
            # Runs while ``session`` is the panel's session, not while the socket is up: a session closed
            # underneath (desync, timeout, cancellation) fails the next !H, which disconnects and notifies.
            # connect() and disconnect() stop this task before they replace the session.
            while self._session is session:
                try:
                    await _send_keep_alive(session, keep_alive)
                except DMPError as e:
                    _LOGGER.warning("Keep-alive send failed, disconnecting: %s", e)
                    # Detach first so disconnect() does not cancel this task.
                    self._keepalive_task = None
                    await self.disconnect()
                    if self._session is None:  # a newer connect() owns the panel: nothing to report
                        await _notify(on_disconnect, e)
                    return
                await asyncio.sleep(self._keepalive_interval)
        finally:
            _LOGGER.debug("Keep-alive loop stopped")

    async def stop_keepalive(self) -> None:
        """Stop periodic keep-alive if running."""
        task, self._keepalive_task = self._keepalive_task, None
        await _cancel(task)

    async def __aenter__(self) -> Self:
        """Async context manager entry (the panel is not connected by it)."""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Async context manager exit: disconnect."""
        await self.disconnect()

    def __repr__(self) -> str:
        """String representation."""
        status = "connected" if self.is_connected else "disconnected"
        return f"<DMPPanel {status}, {len(self._areas)} areas, {len(self._zones)} zones>"

    def _require_session(self) -> Session:
        """Return the live session.

        Raises:
            DMPConnectionError: If not connected.
        """
        if self._session is None or not self._session.is_connected:
            raise DMPConnectionError("Not connected to panel")
        return self._session


def _credentials(account: str, remote_key: str) -> DMPCrypto:
    """Validate the login before any I/O and return the user-code de-obfuscation key.

    Raises:
        DMPInvalidParameterError: If the account is not 1-99999 or the key cannot form a ``!V2`` body.
    """
    registry.LOGIN.build(key=remote_key)
    try:
        return DMPCrypto(int(account), remote_key)
    except ValueError:
        raise DMPInvalidParameterError("account must be 1-99999") from None


async def _cancel(task: asyncio.Task[None] | None) -> None:
    """Cancel a keep-alive ``task`` and wait for it to end."""
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            _LOGGER.debug("Keep-alive task cancelled")


async def _send_keep_alive(session: Session, request: Request) -> None:
    """Send one ``!H`` on ``session``; the ``*H`` itself is not checked yet (PR 7).

    Raises:
        DMPConnectionError: If the session is closed or the connection fails.
        DMPSessionExpiredError: If the panel answers ``+V`` (the session is not logged in).
        DMPTimeoutError: If no reply arrives in time.
        DMPInvalidResponseError: If the reply is undecodable or answers another command.
    """
    reply = await session.request(request)
    if isinstance(reply, SessionClosed):
        raise error_for(request.spec, reply) from None


async def _notify(callback: DisconnectCallback | None, error: Exception) -> None:
    """Call the user's ``on_disconnect`` callback; its own errors are logged, never raised."""
    if callback is None:
        return
    try:
        result = callback(error)
        if inspect.isawaitable(result):
            await result
    except Exception:
        _LOGGER.exception("Keep-alive on_disconnect callback failed")
