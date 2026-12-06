"""Panel core: connection, login, keep-alive and the active-connection guard."""

import logging
import threading
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, ClassVar, Self, cast

from ..crypto import key_term
from ..entities import CommandSender, EntityRegistry
from ..exceptions import DMPCommandError, DMPConnectionError, DMPError, DMPProtocolError, DMPTimeoutError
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

type DisconnectCallback = Callable[[Exception], Awaitable[None] | None]
"""Called with the keep-alive error after the panel has been disconnected."""


async def _load_identity(session: Session) -> PanelIdentity:
    """Read Version ``? `` and Identity ``?ZX1`` (one round trip each) into the panel's identity.

    Logs one WARNING when the firmware is newer than :data:`~pydmp.wire.layouts.NEWEST_VERIFIED_LEVEL` (pages
    then use their newest row layouts).

    Raises:
        DMPConnectionError: If either query is refused, its reply is malformed or it times out; the typed reply
            error is the ``__cause__`` (``connect()`` keeps raising only connection and login errors).
    """
    try:
        version = await session.expect_data(registry.VERSION.build())
        zx1 = await session.expect_data(registry.IDENTITY.build())
        identity = build_identity(version, zx1)
    except (DMPCommandError, DMPProtocolError, DMPTimeoutError) as exc:
        raise DMPConnectionError("panel identity read failed") from exc
    if identity.firmware_level > NEWEST_VERIFIED_LEVEL:
        _LOGGER.warning(
            "Panel firmware level %d is newer than the newest verified level %d; using the newest row layouts",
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

    def __init__(self, port: int = DEFAULT_PORT, timeout: float = 10.0) -> None:
        """Initialize panel.

        Args:
            port: TCP port (default: 2011)
            timeout: Connection and reply timeout in seconds
        """
        self.port = port
        self.timeout = timeout
        self._session: Session | None = None
        # The ?P= seed inputs, set at login: the account number and the key's term (never the key itself).
        self._account_number = 0
        self._key_term: int | None = None
        self._active_key: tuple[str, int, str] | None = None
        # DMPPanel adds the commands of ControlMixin and StatusMixin, so it is the handles' CommandSender.
        self._registry = EntityRegistry(cast("CommandSender", self))
        self._keepalive: KeepAlive | None = None
        self._last_snapshot: PanelSnapshot | None = None
        self._identity: PanelIdentity | None = None

    @property
    def is_connected(self) -> bool:
        """Check if connected to panel."""
        return self._session is not None and self._session.is_connected

    @property
    def identity(self) -> PanelIdentity:
        """MAC, serial, model, firmware level and build date, read once by each successful ``connect()``.

        Reading it sends nothing. It stays readable after ``disconnect()`` (for diagnostics) and is read again on
        every new connection, so a reconnect refreshes it.

        Raises:
            DMPConnectionError: If the panel has never connected.
        """
        if self._identity is None:
            raise DMPConnectionError("not connected")
        return self._identity

    async def connect(self, host: str, account: str, remote_key: str) -> None:
        """Connect to panel, log in and read its identity (``? `` and ``?ZX1``, see :attr:`identity`).

        Only the panel's ``+V0``/``+V1`` banner logs in; on any failure the socket is closed before the
        error is raised, so ``connect()`` can be called again.

        Args:
            host: Panel IP address or hostname
            account: Panel account, 1-5 digits
            remote_key: Remote key for authentication

        Raises:
            DMPAuthenticationError: If the panel refuses the login; ``reason`` says why and
                ``requires_reauth`` is true only for a wrong key.
            DMPConnectionError: If the connection fails, the login reply is not a login reply, another
                live panel instance holds the same host, port and account, or the identity read is refused, malformed
                or times out (the typed reply error is the ``__cause__``), or ``disconnect()`` ran before it finished.
            DMPInvalidParameterError: If the account is not 1-5 digits or the remote key is not at most 8
                printable ASCII bytes (before any I/O).
            DMPTimeoutError: If the connection attempt times out
        """
        if self.is_connected:
            _LOGGER.warning("Already connected")
            return
        session = Session(account=account)
        key8 = registry.LOGIN.build(key=remote_key).body[len("!V2") :]
        _LOGGER.info("Connecting to panel at %s:%s", host, self.port)
        self._reset_connection_state()
        self._claim((host, self.port, account.strip().rjust(5, "0")))
        self._session = session
        try:
            await session.open(host, self.port, timeout=self.timeout)
            await session.login(remote_key)
            identity = await _load_identity(session)
        except BaseException:
            # Any failed login closes the socket and releases the guard, so connect() can be retried; a
            # superseded attempt leaves the newer connection's session and guard alone.
            if self._session is session:
                self._session = None
                self._release()
            await session.close()
            raise
        if self._session is not session:
            # disconnect() ran meanwhile (maybe followed by a new connect()): install nothing on its state.
            await session.close()
            raise DMPConnectionError("connect() was superseded by disconnect()")
        self._identity = identity
        self._account_number, self._key_term = int(account), key_term(key8)
        _LOGGER.info("Panel connected")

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

        Called by ``connect()`` before the new session is installed and by ``disconnect()``, so nothing read or
        derived on one connection is used on the next. Mixins that keep such state extend it.
        """
        self._key_term = None
        self._last_snapshot = None

    def _release(self) -> None:
        with self._active_lock:
            if self._active_key is not None:
                self._active.discard(self._active_key)
                self._active_key = None

    async def disconnect(self) -> None:
        """Disconnect from panel.

        Always releases the active-connection registration and clears state, even when the connection has
        already dropped, so a later ``connect()`` can succeed.
        """
        if self._session is None and self._active_key is None:
            return
        _LOGGER.info("Disconnecting from panel")
        await self.stop_keepalive()
        session, self._session = self._session, None
        self._reset_connection_state()
        if session is not None and session.is_connected:
            try:
                await session.logout()
            except DMPError as e:
                _LOGGER.debug("Panel disconnect send failed: %s", e)
        self._release()
        if session is not None:
            await session.close()

    async def start_keepalive(self, interval: float = 10.0, on_disconnect: DisconnectCallback | None = None) -> None:
        """Start the keep-alive (``!H`` every ``interval`` seconds, send to send) while connected.

        Only ``*H`` counts as an answer. After 3 consecutive missing or wrong replies, the panel's ``+V``
        (idle expiry) or the loss of the connection, the panel is disconnected (so ``is_connected`` is
        False and the active-connection guard is released), then ``on_disconnect`` is called once with
        ``DMPTimeoutError``, ``DMPSessionExpiredError`` or the ``DMPConnectionError``, and the loop ends.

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
            await self.disconnect()
            if on_disconnect is not None:
                await call_maybe_async(on_disconnect, error)

        self._keepalive = KeepAlive(session, interval=interval, on_lost=lost)
        self._keepalive.start()

    async def stop_keepalive(self) -> None:
        """Stop the keep-alive if it runs."""
        keep_alive, self._keepalive = self._keepalive, None
        if keep_alive is not None:
            await keep_alive.stop()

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
        if self._session is None or not self._session.is_connected:
            raise DMPConnectionError("Not connected to panel")
        return self._session
