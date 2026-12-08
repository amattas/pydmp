"""``expect_ack``/``expect_data``: ``Session.request`` narrowed to the success reply a command expects.

The reply checks and the refusal mapping live in :mod:`._outcome`.
"""

from typing import Protocol

from ..exceptions import DMPCommandNAKError
from ..wire.replies import Ack, Data, Reply
from ..wire.spec import Request
from ._outcome import error_for


class _Requester(Protocol):
    async def request(self, request: Request, /) -> Reply: ...


class ExpectReplies:
    """``expect_ack`` and ``expect_data`` over the host's ``request`` (mixed into ``Session``)."""

    async def expect_ack(
        self: _Requester, request: Request, *, error: type[DMPCommandNAKError] = DMPCommandNAKError
    ) -> Ack:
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
            DMPSessionExpiredError: When the panel answers ``+V`` (the session is not logged in: idle
                expiry, open item 2 **[bench]**, or a request before login on a listener that requires
                it, open item 1 **[bench]**).
            DMPInvalidParameterError: If the request's spec is not a registry spec (nothing is sent).
            DMPHazardousDisabledError: If the spec is hazardous and ``allow_hazardous`` is off (nothing is sent).
            DMPConnectionError: If the session is closed or the connection fails.
            DMPTimeoutError: If no reply arrives in time (the session is then closed).
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command (the session
                is then closed).
        """
        return await _expect(self, request, Ack, error)

    async def expect_data(
        self: _Requester, request: Request, *, error: type[DMPCommandNAKError] = DMPCommandNAKError
    ) -> Data:
        """Send a query and return its ``*`` data reply.

        Args:
            request: A request built from a registry spec that is answered by ``Data``.
            error: The exception a ``-`` refusal raises.

        Returns:
            The data reply.

        Raises:
            DMPCommandNAKError: ``error`` when the panel refuses the query.
            DMPCommandRejectedError: When the panel answers ``--``.
            DMPSessionExpiredError: When the panel answers ``+V`` (the session is not logged in: idle
                expiry, open item 2 **[bench]**, or a request before login on a listener that requires
                it, open item 1 **[bench]**).
            DMPInvalidParameterError: If the request's spec is not a registry spec (nothing is sent).
            DMPHazardousDisabledError: If the spec is hazardous and ``allow_hazardous`` is off (nothing is sent).
            DMPConnectionError: If the session is closed or the connection fails.
            DMPTimeoutError: If no reply arrives in time (the session is then closed).
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command (the session
                is then closed).
        """
        return await _expect(self, request, Data, error)


async def _expect[R: (Ack, Data)](
    requester: _Requester, request: Request, kind: type[R], error: type[DMPCommandNAKError]
) -> R:
    reply = await requester.request(request)
    if isinstance(reply, kind):
        return reply
    raise error_for(request.spec, reply, error) from None
