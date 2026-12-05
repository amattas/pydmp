"""Synchronous wrapper for one panel session: login, typed requests, logout."""

import asyncio
import logging
from typing import Any

from .exceptions import DMPCommandError, DMPConnectionError, DMPError, DMPProtocolError
from .session.session import Session
from .session.transport import DEFAULT_PORT
from .wire import registry
from .wire.replies import Reply
from .wire.spec import Request

_LOGGER = logging.getLogger(__name__)


class DMPTransportSync:
    """Synchronous session: connect (and log in), send registry requests, disconnect."""

    def __init__(
        self,
        host: str,
        account: str,
        remote_key: str,
        port: int = DEFAULT_PORT,
        timeout: float = 10.0,
    ):
        """Initialize sync transport.

        Raises:
            DMPInvalidParameterError: If the account is not 1-5 digits or the remote key is not 8 printable
                ASCII bytes (no socket opens).
        """
        registry.LOGIN.build(key=remote_key)  # validates the key before any socket opens
        self._key = remote_key
        self._session = Session(account=account)
        self._host, self._port, self._timeout = host, port, timeout
        self._loop: asyncio.AbstractEventLoop | None = None

    def _get_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None or self._loop.is_closed():
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                self._loop = asyncio.new_event_loop()
                asyncio.set_event_loop(self._loop)
        return self._loop

    def _run(self, coro: Any) -> Any:
        loop = self._get_loop()
        return loop.run_until_complete(coro)

    @property
    def is_connected(self) -> bool:
        return self._session.is_connected

    def connect(self) -> None:
        """Open the connection and log in; a no-op when already connected.

        A login refusal (``-VC``, ``-VA``, ``-VB``, ``-VU``) is not detected yet; a reply that is not a
        login reply (``--``, ``+V``, an undecodable banner) fails the connect and closes the connection.

        Raises:
            DMPConnectionError: If the connection fails or the login reply is not a login reply (the
                decoded error is the ``__cause__``).
            DMPTimeoutError: If the connection attempt or the login reply times out.
        """
        if self.is_connected:
            return
        self._run(self._session.open(self._host, self._port, timeout=self._timeout))
        try:
            self._run(self._session.login(self._key))
        except (DMPCommandError, DMPProtocolError) as exc:
            self._run(self._session.close())
            raise DMPConnectionError(f"Panel login failed: {exc}") from exc

    def disconnect(self) -> None:
        """Log out (best effort) and close the connection."""
        try:
            self._run(self._session.logout())
        except DMPError as e:
            # Non-fatal if the connection is already closed
            _LOGGER.debug("Transport disconnect send failed: %s", e)
        self._run(self._session.close())

    def send_command(
        self,
        request: Request,
        encrypt_user_code: bool = False,
        user_code: str | None = None,
    ) -> Reply:
        """Send a registry request and return its decoded reply.

        A ``?WA``/``?WB``/``?WX`` request holds its cursor group for this one request only.

        Raises:
            DMPInvalidParameterError: If the request's spec is not in the registry or its body does not
                match its values, before any I/O.
            DMPConnectionError: If not connected or the connection fails.
            DMPInvalidResponseError: If the reply is undecodable or answers another command.
        """
        reply: Reply = self._run(self._send(request))
        return reply

    async def _send(self, request: Request) -> Reply:
        group = request.spec.cursor
        if group is None:
            return await self._session.request(request)
        async with self._session.cursor(group):
            return await self._session.request(request)

    def __enter__(self) -> "DMPTransportSync":
        self.connect()
        return self

    def __exit__(self, *args: Any) -> None:
        self.disconnect()
