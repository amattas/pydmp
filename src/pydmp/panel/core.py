"""Panel core: connection, login, keep-alive and the active-connection guard."""

import asyncio
import contextlib
import logging
import threading
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, ClassVar, Final, Self, cast

from ..crypto import key_term, key_term_proven
from ..entities import CommandSender, EntityRegistry
from ..exceptions import (
    DMPCommandError,
    DMPConnectionError,
    DMPError,
    DMPInvalidParameterError,
    DMPProtocolError,
    DMPTimeoutError,
)
from ..model.snapshot import PanelIdentity
from ..session.keepalive import KeepAlive, call_maybe_async
from ..session.session import Session
from ..session.transport import DEFAULT_PORT
from ..wire import registry
from ..wire.layouts import NEWEST_VERIFIED_LEVEL
from ..wire.pages.system import build_identity

if TYPE_CHECKING:
    from ..model.snapshot import PanelSnapshot

_LOGGER = logging.getLogger(__name__)

_LAST_ACCOUNT: Final = 99999

type DisconnectCallback = Callable[[Exception], Awaitable[None] | None]
"""Called with the keep-alive error after the panel has been disconnected."""


async def _load_identity(session: Session) -> PanelIdentity:
    """Read Version ``? `` and Identity ``?ZX1`` (one round trip each) into the panel's identity.

    Logs one WARNING when the firmware is newer than :data:`~pydmp.wire.layouts.NEWEST_VERIFIED_LEVEL` (pages
    then use their newest row layouts, except the programming pages, which refuse levels 600 and up).

    Raises:
        DMPConnectionError: If either query is refused, its reply is malformed or it times out; the typed reply
            error is the ``__cause__`` (``connect()`` keeps raising only connection and login errors). The
            session is logged out (best effort) first, like ``disconnect()``: whether closing the socket frees
            a logged-in session is unconfirmed (double login **[bench]**, open item 2).
    """
    try:
        version = await session.expect_data(registry.VERSION.build())
        zx1 = await session.expect_data(registry.IDENTITY.build())
        identity = build_identity(version, zx1)
    except (DMPCommandError, DMPProtocolError, DMPTimeoutError) as exc:
        with contextlib.suppress(DMPError):
            await session.logout()
        raise DMPConnectionError("panel identity read failed") from exc
    if identity.firmware_level > NEWEST_VERIFIED_LEVEL:
        _LOGGER.warning(
            "Panel firmware level %d is newer than the newest verified level %d; using the newest row layouts"
            " (programming pages refuse levels 600 and up)",
            identity.firmware_level,
            NEWEST_VERIFIED_LEVEL,
        )
    return identity


class _PanelCore:
    """Connection state shared by the panel mixins.

    One live instance per panel: ``_active`` holds ``(host, port, account)`` keys, the account
    zero-padded to 5 digits ("Framing": ``1`` and ``00001`` are one account). Sync facades run panels on
    separate loop threads, so check-and-add happens under a thread lock.
    """

    _active: ClassVar[set[tuple[str, int, str]]] = set()
    _active_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0, *, allow_hazardous: bool = False) -> None:
        """Initialize panel.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
            allow_hazardous: Allow hazardous commands (``@hazardous`` methods; docs/guide/safety.md); fixed for
                the panel's lifetime.

        Raises:
            DMPInvalidParameterError: If ``allow_hazardous`` is not a bool.
        """
        if not isinstance(allow_hazardous, bool):  # a truthy "0" from a config file must not open the gate
            raise DMPInvalidParameterError("allow_hazardous: must be a bool")
        self.port = port
        self.timeout = timeout
        self._allow_hazardous = allow_hazardous
        self._session: Session | None = None
        # The ?P= seed inputs, set at login: the account number and the key's term (never the key itself).
        self._account_number = 0
        self._key_term: int | None = None
        self._key_term_proven = False  # the key is 8 uppercase hex bytes (open item 5 [bench] otherwise)
        self._active_key: tuple[str, int, str] | None = None
        self._login_account: str | None = None  # the last successful login's; kept across disconnects
        # DMPPanel adds the commands of ControlMixin and StatusMixin, so it is the handles' CommandSender.
        self._registry = EntityRegistry(cast("CommandSender", self))
        self._keepalive: KeepAlive | None = None
        self._last_snapshot: PanelSnapshot | None = None
        self._identity: PanelIdentity | None = None
        # Held across a write's read-check-write (write_user's duplicate-code check needs it atomic).
        self._write_lock = asyncio.Lock()
        self._scan_lock = asyncio.Lock()  # get_*() calls made at once before the first refresh share one scan
        self._teardown: asyncio.Task[None] | None = None
        self._user_cache_lock = asyncio.Lock()
        self._user_cache_loaded = False  # set by UsersMixin once a user-code cache refresh completes
        self._user_cache_generation = 0  # bumped by every invalidation; a refresh that spans one is discarded

    async def _refresh_user_cache(self) -> None:
        """Refresh the user-code cache (``UsersMixin`` implements it; ``EventsMixin`` calls it on ``Zu``)."""
        raise NotImplementedError

    @property
    def is_connected(self) -> bool:
        """Check if connected to panel (False once the panel ended the session with ``+V``)."""
        return self._session is not None and self._session.is_connected

    @property
    def allow_hazardous(self) -> bool:
        """Whether hazardous commands may be sent (the constructor's ``allow_hazardous``; read-only)."""
        return self._allow_hazardous

    @property
    def identity(self) -> PanelIdentity:
        """MAC, serial, model, firmware level and build date, read once by each successful ``connect()``.

        Reading it sends nothing. It stays readable after ``disconnect()`` (for diagnostics) and is read again on
        every new connection, so a reconnect refreshes it. Every ``connect()`` call clears it first, so after a
        failed one it never describes an earlier panel.

        Raises:
            DMPConnectionError: If no ``connect()`` has succeeded, or the latest one failed.
        """
        if self._identity is None:
            raise DMPConnectionError("not connected")
        return self._identity

    async def connect(self, host: str, account: str, remote_key: str) -> None:
        """Connect to panel, log in and read its identity (``? `` and ``?ZX1``, see :attr:`identity`).

        Only the panel's ``+V0``/``+V1`` banner logs in; on any failure the socket is closed before the
        error is raised, so ``connect()`` can be called again. A session that is no longer connected (dropped,
        or ended by the panel's ``+V``) is torn down first, with its keep-alive. A ``disconnect()`` while
        connecting wins: ``connect()`` then raises ``DMPConnectionError``.

        Args:
            host: Panel IP address or hostname
            account: Panel account, 1-5 digits
            remote_key: Remote key for authentication

        Raises:
            DMPAuthenticationError: If the panel refuses the login; ``reason`` says why and
                ``requires_reauth`` is true only for a wrong key.
            DMPConnectionError: If the connection fails, the login reply is not a login reply, another
                live panel instance holds the same host, port and account, ``disconnect()`` ran meanwhile, or
                the identity read is refused, malformed or times out (the typed reply error is the ``__cause__``).
            DMPInvalidParameterError: If the account is not 1-99999 (1-5 digits) or the remote key is not
                at most 8 printable ASCII bytes (before any I/O).
            DMPTimeoutError: If the connection attempt times out
        """
        if self.is_connected:
            _LOGGER.warning("Already connected")
            return
        session, (account_number, term, proven) = self._new_session(account), _credentials(account, remote_key)
        await self.disconnect()  # the stale session and its keep-alive never act on the new one
        _LOGGER.info("Connecting to panel at %s:%s", host, self.port)
        self._identity = None
        self._reset_connection_state()
        self._claim((host, self.port, account.strip().rjust(5, "0")))
        self._session = session
        try:
            await session.open(host, self.port, timeout=self.timeout)
            await session.login(remote_key)
            identity = await _load_identity(session)
        except BaseException:
            # A failed login closes the socket and frees the guard (unless a newer connection holds them): retryable.
            if self._session is session:
                self._session = None
                self._release()
            await session.close()
            raise
        if self._session is not session:  # disconnect() (or a newer connect()) ran meanwhile: install nothing
            await session.close()
            raise DMPConnectionError("Disconnected while connecting")
        self._identity, self._login_account = identity, account
        self._account_number, self._key_term, self._key_term_proven = account_number, term, proven  # never the key
        _LOGGER.info("Panel connected")

    def _new_session(self, account: str) -> Session:
        """A closed session for ``account`` that carries this panel's ``allow_hazardous``."""
        return Session(account=account, allow_hazardous=self._allow_hazardous)

    def _claim(self, key: tuple[str, int, str]) -> None:
        """Register this instance for ``key``.

        An entry left behind by this same instance (e.g. after an unexpected socket drop) must not block
        its own reconnect; only a registration owned by a different live instance is rejected.

        Raises:
            DMPConnectionError: If another live instance holds ``key``.
        """
        with self._active_lock:
            if key in self._active and key != self._active_key:
                raise DMPConnectionError(
                    f"Active connection already exists for {key[0]}:{key[1]} account {key[2]}. "
                    "Only one connection is allowed."
                )
            if self._active_key is not None:
                self._active.discard(self._active_key)
            self._active.add(key)
            self._active_key = key

    def _reset_connection_state(self) -> None:
        """Forget what belongs to one connection: the ``?P=`` seed term and the last snapshot.

        Called by ``connect()`` before the new session is installed and whenever the session is detached
        (``disconnect()`` or a lost keep-alive), so nothing read or derived on one connection is used on the next.
        Mixins that keep such state extend it.
        """
        self._key_term, self._key_term_proven = None, False
        self._last_snapshot = None

    def _release(self) -> None:
        with self._active_lock:
            if self._active_key is not None:
                self._active.discard(self._active_key)
                self._active_key = None

    async def disconnect(self) -> None:
        """Disconnect from panel.

        Always releases the active-connection registration and clears state, even when the connection has
        already dropped or the call is cancelled during the logout, so a later ``connect()`` can succeed. The
        registration is released before the ``!V0``, so a slow logout never releases a newer connection's; a
        teardown still running (the keep-alive's) is waited for, so the old socket is closed when this
        returns. A keep-alive ``!H`` on the wire is not waited for: it is cancelled, which closes the session
        (no ``!V0`` then).
        """
        await self._stop_keepalive(abort=True)
        self._detach()
        if self._teardown is not None and not self._teardown.done():
            await asyncio.shield(self._teardown)

    def _detach(self) -> None:
        """Forget the session and release the guard; its ``!V0`` and close run on the teardown task."""
        session, self._session = self._session, None
        self._reset_connection_state()
        self._release()
        if session is not None:
            _LOGGER.info("Disconnecting from panel")
            self._teardown = asyncio.create_task(_close(session), name="pydmp-disconnect")

    async def start_keepalive(self, interval: float = 10.0, on_disconnect: DisconnectCallback | None = None) -> None:
        """Start the keep-alive (``!H`` every ``interval`` seconds, send to send) while connected.

        Only ``*H`` counts as an answer. After 3 consecutive missing or wrong replies, the panel's ``+V``
        (idle expiry) or the loss of the connection, including because another request closed the session
        in between, the panel is disconnected (so ``is_connected`` is False and the active-connection guard
        is released), then ``on_disconnect`` is called once with ``DMPTimeoutError``,
        ``DMPSessionExpiredError`` or the ``DMPConnectionError``, and the loop ends. The callback does not
        wait for the ``!V0`` to the lost session; a later ``disconnect()`` does.

        Args:
            interval: Seconds between keep-alive messages (default 10, at least 1)
            on_disconnect: Optional sync or async callback called with the error after the panel has
                been disconnected. Exceptions raised by the callback are logged and swallowed.

        Raises:
            DMPConnectionError: If not connected.
        """
        session = self._require_session()
        await self.stop_keepalive()

        async def lost(error: DMPConnectionError) -> None:
            if self._session is not session:  # connect() or disconnect() already replaced the watched session
                return
            await self.stop_keepalive()  # inside the keep-alive task: returns at once
            self._detach()  # a silent panel must not hold the callback back by a !V0 timeout
            if on_disconnect is not None:
                await call_maybe_async(on_disconnect, error)

        self._keepalive = KeepAlive(session, interval=interval, on_lost=lost)
        self._keepalive.start()

    async def stop_keepalive(self) -> None:
        """Stop the keep-alive if it runs; a ``!H`` already on the wire is waited for (up to ``timeout``).

        ``disconnect()`` stops the keep-alive itself, without that wait.
        """
        await self._stop_keepalive(abort=False)

    async def _stop_keepalive(self, *, abort: bool) -> None:
        keep_alive, self._keepalive = self._keepalive, None
        if keep_alive is not None:
            await keep_alive.stop(abort=abort)

    async def __aenter__(self) -> Self:
        """Async context manager entry (the panel is not connected by it)."""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Async context manager exit: disconnect."""
        await self.disconnect()

    def __repr__(self) -> str:
        """String representation."""
        status = "connected" if self.is_connected else "disconnected"
        return f"<DMPPanel {status}, {len(self._registry.areas)} areas, {len(self._registry.zones)} zones>"

    def _require_session(self) -> Session:
        """Return the live session.

        Raises:
            DMPConnectionError: If not connected.
        """
        session = self._session
        if session is None or not (session.is_connected or session.expired):
            raise DMPConnectionError("Not connected to panel")
        return session  # an expired session raises DMPSessionExpiredError from its request, sending nothing


def _credentials(account: str, remote_key: str) -> tuple[int, int, bool]:
    """Validate the login before any I/O; return the account number, key term and whether the term is proven.

    Raises:
        DMPInvalidParameterError: If the account is not 1-99999 or the key cannot form a ``!V2`` body.
    """
    key8 = registry.LOGIN.build(key=remote_key).body[len("!V2") :]
    try:
        number = int(account)
    except ValueError:
        number = 0
    if not 1 <= number <= _LAST_ACCOUNT:
        raise DMPInvalidParameterError("account must be 1-99999")
    return number, key_term(key8), key_term_proven(key8)


async def _close(session: Session) -> None:
    """Log out (``!V0``) while the session is live, then close its socket."""
    try:
        if session.is_connected:
            await session.logout()
    except DMPError as e:
        _LOGGER.debug("Panel disconnect send failed: %s", e)
    finally:
        await session.close()
