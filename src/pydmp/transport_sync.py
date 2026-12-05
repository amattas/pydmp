"""Synchronous wrapper for DMP transport + protocol (bytes + codec)."""

import asyncio
from typing import Any

from .const.protocol import DEFAULT_PORT
from .protocol import (
    DMPProtocol,
    OutputsResponse,
    StatusResponse,
    UserCodesResponse,
    UserProfilesResponse,
)
from .transport import DMPTransport
from .wire import registry
from .wire.framing import encode_request
from .wire.spec import Request


class DMPTransportSync:
    """Synchronous wrapper combining DMPTransport and DMPProtocol."""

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
            DMPInvalidParameterError: If the remote key is not 8 printable ASCII bytes or the account is
                not 1-5 digits (no socket opens).
        """
        self._login = registry.LOGIN.build(key=remote_key)
        encode_request(account, self._login.body)  # an unframeable account fails here, before any I/O
        self._transport = DMPTransport(host, port, timeout)
        self._protocol = DMPProtocol(account, remote_key)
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
        return self._transport.is_connected

    def connect(self) -> None:
        """Establish connection and authenticate."""
        self._run(self._transport.connect())
        self._send(self._login)

    def disconnect(self) -> None:
        """Disconnect gracefully."""
        try:
            self._send(registry.LOGOUT.build())
        except Exception as e:
            # Non-fatal if the connection is already closed
            import logging

            logging.getLogger(__name__).debug("Transport disconnect send failed: %s", e)
        self._run(self._transport.disconnect())

    def send_command(
        self,
        request: Request,
        encrypt_user_code: bool = False,
        user_code: str | None = None,
    ) -> str | StatusResponse | UserCodesResponse | UserProfilesResponse | OutputsResponse | None:
        """Send a registry request and return the decoded response.

        Raises:
            DMPInvalidParameterError: If the request's spec is not in the registry or its body does not
                match its values, before any I/O.
        """
        return self._protocol.decode_response(self._send(request))

    def _send(self, request: Request) -> bytes:
        frame = encode_request(self._protocol.account_number, registry.require_registered(request))
        reply: bytes = self._run(self._transport.send_and_receive(frame))
        return reply

    def __enter__(self) -> "DMPTransportSync":
        self.connect()
        return self

    def __exit__(self, *args: Any) -> None:
        self.disconnect()
