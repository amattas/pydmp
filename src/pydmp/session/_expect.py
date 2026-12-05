"""Reply checks for ``Session.request`` and its ``expect_ack``/``expect_data`` helpers.

A reply must be one the request's spec expects (or ``Nak``/``Rejected``, which answer any command), so a
reply to another request (a desync) raises instead of passing for this one.
"""

from typing import Final, Protocol

from ..exceptions import (
    DMPArmRefusedError,
    DMPCommandNAKError,
    DMPCommandRejectedError,
    DMPError,
    DMPInvalidResponseError,
)
from ..wire.codes import NakCode
from ..wire.replies import Ack, Data, Nak, Rejected, Reply
from ..wire.spec import CommandSpec, Request

_ANY_COMMAND: Final = (Nak, Rejected)
_ARM_REFUSALS: Final = frozenset({NakCode.CS, NakCode.CL})


def check_reply(spec: CommandSpec, reply: Reply) -> None:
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
            DMPSessionExpiredError: When the panel answers ``+V`` (the session is not logged in).
            DMPInvalidParameterError: If the request's spec is not a registry spec (nothing is sent).
            DMPConnectionError: If the session is closed or the connection fails.
            DMPTimeoutError: If no reply arrives in time (the session is then closed).
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command.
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
            DMPSessionExpiredError: When the panel answers ``+V`` (the session is not logged in).
            DMPInvalidParameterError: If the request's spec is not a registry spec (nothing is sent).
            DMPConnectionError: If the session is closed or the connection fails.
            DMPTimeoutError: If no reply arrives in time (the session is then closed).
            DMPInvalidResponseError: If the reply cannot be decoded or answers another command.
        """
        return await _expect(self, request, Data, error)


async def _expect[R: (Ack, Data)](
    requester: _Requester, request: Request, kind: type[R], error: type[DMPCommandNAKError]
) -> R:
    reply = await requester.request(request)
    if isinstance(reply, kind):
        return reply
    raise _refusal(request.spec, reply, error) from None
