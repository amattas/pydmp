"""Reply outcomes: whether a reply answers a spec, and the one exception for a reply that is not success."""

from typing import Final

from ..exceptions import (
    DMPArmRefusedError,
    DMPCommandNAKError,
    DMPCommandRejectedError,
    DMPError,
    DMPInvalidResponseError,
    DMPSessionExpiredError,
)
from ..wire.codes import ARM_REFUSALS
from ..wire.replies import Ack, Data, Nak, Rejected, Reply, SessionClosed
from ..wire.spec import CommandSpec

_ANY_COMMAND: Final = (Nak, Rejected, SessionClosed)


def check_reply(spec: CommandSpec, reply: Reply) -> None:
    """Raise unless ``reply`` can answer a request built from ``spec``.

    A ``-`` refusal may answer any command, except the faulted-zone arm refusals (``-CS``/``-CL``), which
    answer only a spec that lists them in ``reply_codes`` (the arm).

    Raises:
        DMPInvalidResponseError: If the reply kind, ``Ack`` code or ``Data`` root belongs to another command,
            or an arm refusal answers anything but an arm.
    """
    if isinstance(reply, Nak) and reply.code in ARM_REFUSALS and reply.code not in spec.reply_codes:
        raise DMPInvalidResponseError(f"{spec.name}: an arm refusal (-{reply.code}) that answers another command")
    if isinstance(reply, _ANY_COMMAND):
        return
    code = reply.code if isinstance(reply, Ack) else reply.root if isinstance(reply, Data) else None
    if type(reply) not in spec.expects or (code is not None and code not in spec.reply_codes):
        raise DMPInvalidResponseError(f"{spec.name}: a {type(reply).__name__} reply that answers another command")


def error_for(
    spec: CommandSpec,
    reply: Reply,
    error: type[DMPCommandNAKError] = DMPCommandNAKError,
) -> DMPError:
    """The one exception for a reply that is not the success ``spec`` expects (the single mapping).

    Args:
        spec: The command the reply answers.
        reply: The reply.
        error: The exception a ``-`` refusal maps to (``-CS``/``-CL`` always map to ``DMPArmRefusedError``).

    Returns:
        The exception to raise.
    """
    if isinstance(reply, Nak):
        return (DMPArmRefusedError if reply.code in ARM_REFUSALS else error)(spec.name, reply)
    if isinstance(reply, Rejected):
        return DMPCommandRejectedError(spec.name, reply)
    if isinstance(reply, SessionClosed):
        return DMPSessionExpiredError(f"{spec.name}: the panel session is not logged in (+V)")
    return DMPInvalidResponseError(f"{spec.name}: a {type(reply).__name__} reply")
