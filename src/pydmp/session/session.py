"""``Session``: typed requests and replies over one panel connection (docs/protocol.md "Framing", "Session").

Every request goes through :meth:`Session.request`: the registry is the allow-list at the send path (by
identity), a ``Tier.HAZARDOUS`` request needs ``allow_hazardous``, one frame is on the wire at a time (the
session's wire lock, held until the reply is routed), both frames are logged redacted (root and length only
for a sensitive command or inside a ``@sensitive`` call), and the reply is decoded and checked against the
command's spec, so a reply to some other request (a desync) raises instead of passing for this one. One
reader task (:mod:`._pump`) reads every frame, so an unsolicited ``+V`` ends the session whenever it arrives.
"""

import asyncio
import logging
from typing import Final, final

from .._log import in_sensitive_scope
from ..exceptions import (
    DMPAuthenticationError,
    DMPConnectionError,
    DMPError,
    DMPInvalidParameterError,
    DMPInvalidResponseError,
    DMPSessionExpiredError,
    DMPTimeoutError,
)
from ..safety import refuse_unless_allowed
from ..wire import registry
from ..wire.framing import account_field, encode_request
from ..wire.replies import (
    KeepAlive,
    LoginAccepted,
    LoginRefused,
    Reply,
    SessionClosed,
)
from ..wire.spec import Request
from ._cursor import CursorLocks
from ._expect import ExpectReplies
from ._outcome import check_reply
from ._pump import Pump, SessionState
from .transport import ConnectionFactory, Pacer, Transport, log_frame

_LOGGER = logging.getLogger(__name__)

_LOGOUT: Final = registry.LOGOUT.build()


@final
class Session(ExpectReplies, CursorLocks):
    """One panel connection: open, log in, send typed requests, log out, close.

    A request interrupted after its frame was sent (timeout or cancellation), or answered by a reply that
    cannot be decoded or answers another command, leaves the session closed, because its real reply could
    otherwise be read as the next request's. A keep-alive timeout leaves it open instead: the next other
    request first waits for that late reply (any kind), and closes the session without sending if it never
    comes.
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
        super().__init__()
        self._account = account_field(account)
        if not isinstance(allow_hazardous, bool):  # a truthy "0" from a config file must not open the gate
            raise DMPInvalidParameterError("allow_hazardous: must be a bool")
        self._allow_hazardous = allow_hazardous
        self._pacer = pacer
        self._factory = connection_factory
        self._transport: Transport | None = None
        self._pump: Pump | None = None
        self._closing: asyncio.Task[None] | None = None
        self._wire = asyncio.Lock()

    @property
    def is_connected(self) -> bool:
        """Whether the connection is open and the panel has not ended the session."""
        live = self._pump is not None and self._pump.state in {SessionState.OPEN, SessionState.LOGGED_IN}
        return live and self._transport is not None and self._transport.is_connected

    @property
    def expired(self) -> bool:
        """Whether the panel ended the session (``+V``); its socket may still be open."""
        return self._pump is not None and self._pump.state is SessionState.EXPIRED

    @property
    def allow_hazardous(self) -> bool:
        """Whether ``Tier.HAZARDOUS`` requests may be sent (the constructor's ``allow_hazardous``; read-only)."""
        return self._allow_hazardous

    async def open(self, host: str, port: int, *, timeout: float) -> None:  # noqa: ASYNC109 - connection setting
        """Open the connection, closing any connection this session still holds (never orphaned).

        Args:
            host: Panel host.
            port: Panel port.
            timeout: Seconds to wait for the connection and for each reply.

        Raises:
            DMPTimeoutError: If the connection is not established in time.
            DMPConnectionError: If the connection fails, or :meth:`close` ran while connecting.
        """
        await self.close()
        transport = Transport(host, port, timeout, pacer=self._pacer, connection_factory=self._factory)
        self._transport = transport
        await transport.connect()
        if self._transport is not transport:  # close() ran meanwhile: nothing may use this socket
            await transport.disconnect()
            raise DMPConnectionError("Session closed while connecting")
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
                reply (empty, ``--``, ``+V``, malformed or another command's; an undecodable or foreign
                reply also closes the session).
        """
        request = registry.LOGIN.build(key=remote_key)
        _LOGGER.info("Logging in to account %s", self._account.strip())
        try:
            async with self._wire:  # !V0 then !V2 back to back: nothing may reach the logged-out session
                if self._pump is not None and self._pump.state is SessionState.LOGGED_IN:
                    # Logout !V0: send it before logging in again on the same socket (a second !V2 gets -VB).
                    self._logged_out(await self._exchange(_LOGOUT))
                reply = await self._exchange(request)
        except DMPSessionExpiredError as exc:  # +V answering !V2 is a failed login, not an idle expiry
            raise DMPConnectionError("login not acknowledged: SessionClosed") from exc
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
        self._logged_out(await self.request(_LOGOUT))

    def _logged_out(self, reply: Reply) -> None:
        if not isinstance(reply, SessionClosed):
            raise DMPConnectionError(f"logout not acknowledged: {type(reply).__name__}")
        self._pump_mark(SessionState.OPEN)

    async def close(self) -> None:
        """Close the connection; a no-op when closed (an :meth:`open` still connecting then fails).

        Overlapping calls share one close, which finishes even if its caller is cancelled.
        """
        pump, self._pump = self._pump, None
        transport, self._transport = self._transport, None
        if pump is not None or transport is not None:
            self._closing = asyncio.create_task(_shut(pump, transport), name="pydmp-session-close")
        if self._closing is not None:
            await asyncio.shield(self._closing)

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

    async def request(self, request: Request) -> Reply:
        """Send one request and return its decoded reply.

        Args:
            request: A request built from a :mod:`pydmp.wire.registry` spec.

        Returns:
            The reply: one of the spec's expected kinds, or ``Nak`` or ``Rejected``.

        Raises:
            DMPInvalidParameterError: If the request's spec is not a registry spec or its body does not match
                its values (nothing is sent).
            DMPHazardousDisabledError: If the spec is ``Tier.HAZARDOUS`` and the session was built without
                ``allow_hazardous`` (nothing is sent).
            RuntimeError: If the spec has a cursor group the current task does not hold (programming error;
                nothing is sent).
            DMPSessionExpiredError: If the panel answers ``+V``, or already ended the session (then nothing
                is sent).
            DMPConnectionError: If the session is closed, the panel closed it or the connection failed.
            DMPTimeoutError: If no reply arrives in time: the session's timeout, or the spec's when it is
                longer (the session is then closed, except after a keep-alive), or a timed-out keep-alive's
                late reply never came (closed; nothing sent).
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command (the session
                is then closed).
        """
        registry.require_registered(request)  # the body now matches its values: request.body is the checked body
        refuse_unless_allowed(request.spec, allowed=self._allow_hazardous)
        self._require_cursor(request.spec)
        async with self._wire:
            return await self._exchange(request)

    async def _exchange(self, request: Request) -> Reply:
        """:meth:`request` after its checks, with the wire lock held (runs in the caller's task)."""
        spec = request.spec
        if KeepAlive not in spec.expects:
            await self._settle()
        await self._live()[0].pace()
        # Read in the caller's task: the reader task that logs the reply cannot see this task's scope.
        sensitive = spec.sensitive or in_sensitive_scope()
        # The reply slot opens only now: a frame that arrived while pacing answers nothing sent.
        transport, pump = self._live()
        frame = encode_request(self._account, request.body)
        log_frame(">>>", frame, sensitive=sensitive)
        future = pump.expect(spec, sensitive=sensitive)
        try:
            await transport.send(frame)
            # A slow command (spec.timeout) never waits less than the session default.
            timeout = transport.timeout if spec.timeout is None else max(spec.timeout, transport.timeout)
            reply = await asyncio.wait_for(future, timeout)
            check_reply(spec, reply)
        except TimeoutError as exc:
            if KeepAlive not in spec.expects:
                await self.close()
            raise DMPTimeoutError("No reply from panel within the timeout") from exc
        except (asyncio.CancelledError, DMPInvalidResponseError):
            # Out of step with the panel: the real reply may still come and must never answer the next request.
            await self.close()
            raise
        finally:  # a !H timeout leaves its slot open: the late reply goes there (see _settle)
            if future.done() and not future.cancelled():
                future.exception()  # the reader failed it while send() raised: mark it retrieved
        return reply

    async def _settle(self) -> None:
        """Take the late reply a timed-out ``!H`` still owes, so it cannot answer the request about to go.

        Raises:
            DMPTimeoutError: If it does not come in time (the session is then closed; nothing is sent).
        """
        transport, pump = self._live()
        if not pump.owed:
            return
        late = pump.expect(registry.KEEP_ALIVE, sensitive=False)  # only the keep-alive's *H is owed
        try:
            await asyncio.wait_for(late, transport.timeout)
        except TimeoutError as exc:
            await self.close()
            raise DMPTimeoutError("No late reply to a timed-out keep-alive; nothing was sent") from exc
        except DMPError:  # an undecodable late reply settles it too; a +V or EOF is reported by _live() next
            _LOGGER.debug("Late keep-alive reply was undecodable, or the session ended")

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


async def _shut(pump: Pump | None, transport: Transport | None) -> None:
    """Stop the reader, then close the socket (on the session's close task)."""
    if pump is not None:
        await pump.stop()
    if transport is not None:
        await transport.disconnect()
