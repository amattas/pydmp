"""``Session``: typed requests and replies over one panel connection (docs/protocol.md "Framing", "Session").

Every request goes through :meth:`Session.request`: the registry is the allow-list at the send path (by
identity), a ``Tier.HAZARDOUS`` request needs ``allow_hazardous``, one frame is on the wire at a time (the
session's wire lock, held until the reply is routed), both frames are logged redacted (root and length only
for a sensitive command or inside a ``@sensitive`` call), and the reply is decoded and checked against the
command's spec, so a reply to some other request (a desync) raises instead of passing for this one. One
reader task (:mod:`._pump`) reads every frame, so an unsolicited ``+V`` ends the session whenever it arrives.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from typing import Final, final

from .._log import in_sensitive_scope
from ..exceptions import (
    DMPArmRefusedError,
    DMPAuthenticationError,
    DMPCommandNAKError,
    DMPCommandRejectedError,
    DMPConnectionError,
    DMPError,
    DMPInvalidParameterError,
    DMPInvalidResponseError,
    DMPSessionExpiredError,
    DMPTimeoutError,
)
from ..safety import refuse_unless_allowed
from ..wire import registry
from ..wire.codes import NakCode
from ..wire.framing import account_field, encode_request
from ..wire.replies import (
    Ack,
    Data,
    KeepAlive,
    LoginAccepted,
    LoginRefused,
    Nak,
    Rejected,
    Reply,
    SessionClosed,
)
from ..wire.spec import CommandSpec, CursorGroup, Request
from ._pump import Pump, SessionState
from .transport import ConnectionFactory, Pacer, Transport, log_frame

_LOGGER = logging.getLogger(__name__)

_ANY_COMMAND: Final = (Nak, Rejected)
_ARM_REFUSALS: Final = frozenset({NakCode.CS, NakCode.CL})
_LOGOUT: Final = registry.LOGOUT.build()


def _check_reply(spec: CommandSpec, reply: Reply) -> None:
    """Raise unless ``reply`` can answer a request built from ``spec``.

    Raises:
        DMPInvalidResponseError: If the reply kind, ``Ack`` code or ``Data`` root belongs to another command.
    """
    if isinstance(reply, _ANY_COMMAND):
        return
    code = reply.code if isinstance(reply, Ack) else reply.root if isinstance(reply, Data) else None
    if type(reply) not in spec.expects or (code is not None and code not in spec.reply_codes):
        raise DMPInvalidResponseError(f"{spec.name}: a {type(reply).__name__} reply that answers another command")


def _refusal(spec: CommandSpec, reply: Reply, error: type[DMPCommandNAKError]) -> DMPError:
    """The one exception for a reply that is not the success ``spec`` expects (the single raise site)."""
    if isinstance(reply, Nak):
        return (DMPArmRefusedError if reply.code in _ARM_REFUSALS else error)(spec.name, reply)
    if isinstance(reply, Rejected):
        return DMPCommandRejectedError(spec.name, reply)
    return DMPInvalidResponseError(f"{spec.name}: a {type(reply).__name__} reply")


@final
class Session:
    """One panel connection: open, log in, send typed requests, log out, close.

    A request interrupted after its frame was sent (timeout or cancellation) leaves the session closed,
    because its late reply could otherwise be read as the next request's. The one exception is a
    keep-alive timeout: its late reply can only be ``*H`` (routed as unsolicited) or ``+V`` (expiry), so
    the session stays open.
    """

    def __init__(
        self,
        *,
        account: str,
        pacer: Pacer | None = None,
        connection_factory: ConnectionFactory | None = None,
        allow_hazardous: bool = False,
    ) -> None:
        """Create a closed session.

        Args:
            account: Panel account, 1-5 digits.
            pacer: Send pacing; default the transport's 0.3 s interval.
            connection_factory: Opens the stream; default ``asyncio.open_connection``.
            allow_hazardous: Send ``Tier.HAZARDOUS`` requests (docs/guide/safety.md); fixed for the session's
                lifetime.

        Raises:
            DMPInvalidParameterError: If the account is not 1-5 digits, or ``allow_hazardous`` is not a bool.
        """
        self._account = account_field(account)
        if not isinstance(allow_hazardous, bool):  # a truthy "0" from a config file must not open the gate
            raise DMPInvalidParameterError("allow_hazardous: must be a bool")
        self._allow_hazardous = allow_hazardous
        self._pacer = pacer
        self._factory = connection_factory
        self._transport: Transport | None = None
        self._pump: Pump | None = None
        self._wire = asyncio.Lock()
        self._cursor_locks = {group: asyncio.Lock() for group in CursorGroup}
        self._cursor_owners: dict[CursorGroup, asyncio.Task[object] | None] = dict.fromkeys(CursorGroup)

    @property
    def is_connected(self) -> bool:
        """Whether the connection is open."""
        return self._transport is not None and self._transport.is_connected

    @property
    def allow_hazardous(self) -> bool:
        """Whether ``Tier.HAZARDOUS`` requests may be sent (the constructor's ``allow_hazardous``; read-only)."""
        return self._allow_hazardous

    async def open(self, host: str, port: int, *, timeout: float) -> None:  # noqa: ASYNC109 - connection setting
        """Open the connection.

        Args:
            host: Panel host.
            port: Panel port.
            timeout: Seconds to wait for the connection and for each reply.

        Raises:
            DMPTimeoutError: If the connection is not established in time.
            DMPConnectionError: If the connection fails.
        """
        await self.close()
        transport = Transport(host, port, timeout, pacer=self._pacer, connection_factory=self._factory)
        self._transport = transport
        await transport.connect()
        self._pump = Pump(transport)

    async def login(self, remote_key: str) -> LoginAccepted:
        """Send ``!V2`` and return the login banner (docs/protocol.md "Login ``!V2``").

        Only ``+V0…``/``+V1…`` logs in; every other outcome raises.

        Args:
            remote_key: The remote key (right-padded with spaces to 8 bytes).

        Returns:
            The banner.

        Raises:
            DMPInvalidParameterError: If the key is not at most 8 printable ASCII bytes (nothing is sent).
            DMPAuthenticationError: If the panel refuses (``-VC``, ``-VA``, ``-VB``, ``-VU``); ``reason`` says why.
            DMPTimeoutError: If no reply arrives in time (the session is then closed).
            DMPConnectionError: If the session is closed, the connection fails or the reply is not a login
                reply (empty, ``--``, malformed or another command's).
        """
        request = registry.LOGIN.build(key=remote_key)
        if self._pump is not None and self._pump.state is SessionState.LOGGED_IN:
            # Logout !V0: send it before logging in again on the same socket (a second !V2 gets -VB).
            await self.logout()
        _LOGGER.info("Logging in to account %s", self._account.strip())
        try:
            reply = await self.request(request)
        except DMPInvalidResponseError as exc:
            raise DMPConnectionError(f"login not acknowledged: {exc}") from exc
        if isinstance(reply, LoginRefused):
            _LOGGER.warning("Login refused for account %s: %s", self._account.strip(), reply.reason.name)
            raise DMPAuthenticationError(reason=reply.reason)
        if not isinstance(reply, LoginAccepted):
            raise DMPConnectionError(f"login not acknowledged: {type(reply).__name__}")
        self._pump_mark(SessionState.LOGGED_IN)
        return reply

    async def logout(self) -> None:
        """Send ``!V0`` (the panel answers ``+V``).

        Raises:
            DMPConnectionError: If the session is closed, the connection fails or the panel answers
                anything but ``+V``.
            DMPInvalidResponseError: If the reply answers another command.
        """
        reply = await self.request(_LOGOUT)
        if not isinstance(reply, SessionClosed):
            raise DMPConnectionError(f"logout not acknowledged: {type(reply).__name__}")
        self._pump_mark(SessionState.OPEN)

    async def close(self) -> None:
        """Close the connection; a no-op when closed."""
        pump, self._pump = self._pump, None
        if pump is not None:
            await pump.stop()
        if self._transport is not None:
            await self._transport.disconnect()

    async def wait_closed(self) -> DMPConnectionError:
        """Wait until the session ends, and say why.

        The panel's ``+V`` (idle expiry, or a ``+V`` answering a command) resolves it at once with
        ``DMPSessionExpiredError``, while the socket may still be open; EOF, a socket error or
        :meth:`close` resolve it with another ``DMPConnectionError``.

        Returns:
            Why the session ended (returned, not raised); at once if it is not open.
        """
        pump = self._pump
        if pump is None:
            return DMPConnectionError("Not connected to panel")
        return await pump.wait_ended()

    def _pump_mark(self, state: SessionState) -> None:
        if self._pump is not None:
            self._pump.mark(state)

    def cursor(self, group: CursorGroup) -> AbstractAsyncContextManager[None]:
        """Hold a cursor group for a whole scan (docs/protocol.md "Session": ``?WA``/``?WB``/``?WX`` share it).

        Only the task that entered the context may send the group's commands; other tasks wait for the
        group, while commands without a cursor (keep-alive, control) still share the wire between pages.

        Args:
            group: The cursor group.

        Returns:
            An async context manager holding the group's lock.
        """
        return self._hold(group)

    @contextlib.asynccontextmanager
    async def _hold(self, group: CursorGroup) -> AsyncIterator[None]:
        async with self._cursor_locks[group]:
            self._cursor_owners[group] = asyncio.current_task()
            try:
                yield
            finally:
                self._cursor_owners[group] = None

    async def request(self, request: Request) -> Reply:
        """Send one request and return its decoded reply.

        Args:
            request: A request built from a :mod:`pydmp.wire.registry` spec.

        Returns:
            The reply: one of the spec's expected kinds, or ``Nak`` or ``Rejected``.

        Raises:
            DMPInvalidParameterError: If the request's spec is not a registry spec (nothing is sent).
            DMPHazardousDisabledError: If the spec is ``Tier.HAZARDOUS`` and the session was built without
                ``allow_hazardous`` (nothing is sent).
            RuntimeError: If the spec has a cursor group the current task does not hold (programming error;
                nothing is sent).
            DMPSessionExpiredError: If the panel answers ``+V``, or already ended the session (then nothing
                is sent).
            DMPConnectionError: If the session is closed, the panel closed it or the connection failed.
            DMPTimeoutError: If no reply arrives in time: the session's timeout, or the spec's when it is
                longer (the session is then closed, except after a keep-alive).
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command.
        """
        registry.require_registered(request)
        spec = request.spec
        refuse_unless_allowed(spec, allowed=self._allow_hazardous)
        if spec.cursor is not None and self._cursor_owners[spec.cursor] is not asyncio.current_task():
            raise RuntimeError(f"{spec.name}: send it inside session.cursor({spec.cursor.name})")
        # Read in the caller's task: the reader task that logs the reply cannot see this task's scope.
        sensitive = spec.sensitive or in_sensitive_scope()
        async with self._wire:
            transport, pump = self._live()
            frame = encode_request(self._account, request.body)
            log_frame(">>>", frame, sensitive=sensitive)
            future = pump.expect(spec, sensitive=sensitive)
            try:
                await transport.send(frame)
                # A slow command (spec.timeout) never waits less than the session default.
                timeout = transport.timeout if spec.timeout is None else max(spec.timeout, transport.timeout)
                reply = await asyncio.wait_for(future, timeout)
            except TimeoutError as exc:
                if KeepAlive not in spec.expects:
                    await self.close()
                raise DMPTimeoutError("No reply from panel within the timeout") from exc
            except asyncio.CancelledError:
                await self.close()
                raise
            finally:
                pump.forget(future)
        _check_reply(spec, reply)
        return reply

    def _live(self) -> tuple[Transport, Pump]:
        """The open transport and its reader.

        Raises:
            DMPSessionExpiredError: If the panel ended the session.
            DMPConnectionError: If the session is not open.
        """
        transport, pump = self._transport, self._pump
        if pump is not None and pump.state is SessionState.EXPIRED:
            raise DMPSessionExpiredError("the panel ended the session (+V); nothing was sent")
        if transport is None or pump is None or pump.state is SessionState.CLOSED or not transport.is_connected:
            raise DMPConnectionError("Not connected to panel")
        return transport, pump

    async def expect_ack(self, request: Request, *, error: type[DMPCommandNAKError] = DMPCommandNAKError) -> Ack:
        """Send a command and return its ``+`` acknowledgement.

        Args:
            request: A request built from a registry spec that is answered by an ``Ack``.
            error: The exception a ``-`` refusal raises (e.g. ``DMPZoneError``); ``-CS``/``-CL`` always
                raise ``DMPArmRefusedError``.

        Returns:
            The acknowledgement.

        Raises:
            DMPCommandNAKError: ``error`` (or ``DMPArmRefusedError``) when the panel refuses the command.
            DMPCommandRejectedError: When the panel answers ``--``.
            DMPSessionExpiredError: When the panel answers ``+V`` (the session is not logged in).
            DMPInvalidParameterError: If the request's spec is not a registry spec (nothing is sent).
            DMPHazardousDisabledError: If the spec is hazardous and ``allow_hazardous`` is off (nothing is sent).
            DMPConnectionError: If the session is closed or the connection fails.
            DMPTimeoutError: If no reply arrives in time (the session is then closed).
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command.
        """
        return await self._expect(request, Ack, error)

    async def expect_data(self, request: Request, *, error: type[DMPCommandNAKError] = DMPCommandNAKError) -> Data:
        """Send a query and return its ``*`` data reply.

        Args:
            request: A request built from a registry spec that is answered by ``Data``.
            error: The exception a ``-`` refusal raises.

        Returns:
            The data reply.

        Raises:
            DMPCommandNAKError: ``error`` when the panel refuses the query.
            DMPCommandRejectedError: When the panel answers ``--``.
            DMPSessionExpiredError: When the panel answers ``+V`` (the session is not logged in).
            DMPInvalidParameterError: If the request's spec is not a registry spec (nothing is sent).
            DMPHazardousDisabledError: If the spec is hazardous and ``allow_hazardous`` is off (nothing is sent).
            DMPConnectionError: If the session is closed or the connection fails.
            DMPTimeoutError: If no reply arrives in time (the session is then closed).
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command.
        """
        return await self._expect(request, Data, error)

    async def _expect[R: (Ack, Data)](self, request: Request, kind: type[R], error: type[DMPCommandNAKError]) -> R:
        reply = await self.request(request)
        if isinstance(reply, kind):
            return reply
        raise _refusal(request.spec, reply, error) from None
