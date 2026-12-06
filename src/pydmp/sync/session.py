"""``DMPTransportSync``: one blocking panel session over :class:`~pydmp.session.session.Session`."""

import functools
import logging
import weakref
from collections.abc import Callable, Coroutine
from typing import Concatenate, Self, final

from ..exceptions import DMPConnectionError
from ..session.session import Session
from ..session.transport import DEFAULT_PORT
from ..wire import registry
from ..wire.spec import Request
from ._adapter import _sync_property
from ._runner import LoopThread

_LOGGER = logging.getLogger(__name__)

type _SessionCall[**P, R] = Callable[Concatenate[Session, Request, P], Coroutine[object, object, R]]


async def _held[**P, R](
    fn: _SessionCall[P, R], session: Session, request: Request, /, *args: P.args, **kwargs: P.kwargs
) -> R:
    """Await ``fn``, holding the request's cursor group (``?WA``/``?WB``/``?WX``) for this one call."""
    group = request.spec.cursor
    if group is None:
        return await fn(session, request, *args, **kwargs)
    async with session.cursor(group):
        return await fn(session, request, *args, **kwargs)


def _one_request[**P, R](fn: _SessionCall[P, R]) -> Callable[Concatenate["DMPTransportSync", Request, P], R]:
    """Mirror a ``Session`` request method as a blocking method that holds the request's cursor group.

    A sync caller cannot hold ``Session.cursor`` across calls, so each cursor-group request holds its group
    for that one call, as the 1.x ``send_command`` did.
    """

    @functools.wraps(fn)
    def wrapper(self: "DMPTransportSync", request: Request, /, *args: P.args, **kwargs: P.kwargs) -> R:
        return self._runner.run(_held(fn, self._target, request, *args, **kwargs))

    return wrapper


@final
class DMPTransportSync:
    """A synchronous panel session: connect (and log in), send registry requests, disconnect.

    The session runs on a private event loop hosted by a daemon thread; call :meth:`close` (or use
    ``with``) to stop it.
    """

    _runner: LoopThread
    _target: Session

    def __init__(  # noqa: PLR0917 - the 1.x positional call shape
        self, host: str, account: str, remote_key: str, port: int = DEFAULT_PORT, timeout: float = 10.0
    ) -> None:
        """Create a closed session (no socket opens).

        Args:
            host: Panel IP address or hostname.
            account: Panel account, 1-5 digits.
            remote_key: Remote key, at most 8 printable ASCII bytes.
            port: TCP port (default: 2011).
            timeout: Connection and reply timeout in seconds.

        Raises:
            DMPInvalidParameterError: If the account is not 1-5 digits or the remote key is not at most 8
                printable ASCII bytes.
        """
        registry.LOGIN.build(key=remote_key)
        self._target = Session(account=account)
        self._host, self._port, self._timeout, self._remote_key = host, port, timeout, remote_key
        self._runner = LoopThread(name="pydmp-sync-transport")
        weakref.finalize(self, self._runner.close, release=self._target.close)

    is_connected = _sync_property(Session.is_connected)
    """`Session.is_connected` (a plain read on the calling thread; it works after close)."""
    expired = _sync_property(Session.expired)
    """`Session.expired` (a plain read on the calling thread; it works after close)."""
    request = _one_request(Session.request)
    """Blocking `Session.request`; a `?WA`/`?WB`/`?WX` request holds the status cursor for this call."""
    expect_ack = _one_request(Session.expect_ack)
    """Blocking `Session.expect_ack`; a `?WA`/`?WB`/`?WX` request holds the status cursor for this call."""
    expect_data = _one_request(Session.expect_data)
    """Blocking `Session.expect_data`; a `?WA`/`?WB`/`?WX` request holds the status cursor for this call."""

    def connect(self) -> None:
        """Open the connection and log in (``!V2``); a no-op when connected; on any failure it is closed again.

        Raises:
            DMPAuthenticationError: If the panel refuses the login (``reason`` says why).
            DMPConnectionError: If the connection fails, the login reply is not a login reply or the
                facade is closed.
            DMPTimeoutError: If the connection or the login reply times out.
        """
        self._runner.run(self._open())

    def disconnect(self) -> None:
        """Log out (``!V0``) when possible, then close the connection.

        Raises:
            DMPConnectionError: If the facade is closed.
            DMPInvalidResponseError: If the logout reply answers another command (the connection is
                closed anyway).
        """
        self._runner.run(self._close())

    def close(self) -> None:
        """Close the connection (without logging out) and stop the loop thread (idempotent)."""
        self._runner.close(release=self._target.close)

    def __enter__(self) -> Self:
        """Connect.

        Returns:
            This session.

        Raises:
            DMPConnectionError: If the connection fails, or the login reply is not a login reply.
            DMPTimeoutError: If the connection or the login reply times out.
        """
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        """Disconnect, then stop the loop thread."""
        if self._runner.closed:
            return
        try:
            self.disconnect()
        finally:
            self.close()

    async def _open(self) -> None:
        if self._target.is_connected:
            return
        try:
            await self._target.open(self._host, self._port, timeout=self._timeout)
            await self._target.login(self._remote_key)
        except BaseException:
            await self._target.close()
            raise

    async def _close(self) -> None:
        try:
            await self._target.logout()
        except DMPConnectionError as exc:
            # Already closed or never opened: nothing to log out of.
            _LOGGER.debug("Logout skipped (%s); closing", type(exc).__name__)
        finally:
            await self._target.close()
