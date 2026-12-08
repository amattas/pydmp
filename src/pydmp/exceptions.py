"""Exceptions for PyDMP.

Command refusals carry the decoded reply: ``DMPCommandError(command, reply)``, where ``command`` is the
registry name of the refused command (``"bypass_zone"``). Messages carry that name, the status token and
its Remote Link text only, never a request or reply body.
"""

import functools
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from .model.results import FaultedZone
    from .wire.codes import AuthFailure, NakCode
    from .wire.replies import Nak, Reply

__all__ = [
    "DMPAreaError",
    "DMPArmRefusedError",
    "DMPAuthenticationError",
    "DMPCommandError",
    "DMPCommandNAKError",
    "DMPCommandRejectedError",
    "DMPConnectionError",
    "DMPDiscoveryError",
    "DMPError",
    "DMPHazardousDisabledError",
    "DMPInvalidParameterError",
    "DMPInvalidResponseError",
    "DMPOutputError",
    "DMPProtocolError",
    "DMPSessionExpiredError",
    "DMPTimeoutError",
    "DMPUnsupportedFirmwareError",
    "DMPZoneError",
]


class DMPError(Exception):
    """Base exception for DMP errors."""


class DMPConnectionError(DMPError):
    """Connection-related errors."""


class DMPAuthenticationError(DMPConnectionError):
    """The panel refused the login (``-VC``, ``-VA``, ``-VB`` or ``-VU``).

    Attributes:
        reason: Why the panel refused.
        requires_reauth: Whether new credentials are needed: true only for ``AuthFailure.WRONG_KEY``
            (``BUSY`` and ``NOT_ALLOWED`` are "retry later", ``ACCOUNT_MISMATCH`` is a configuration error).
    """

    def __init__(self, message: str = "", *, reason: "AuthFailure") -> None:
        """Create the error.

        Args:
            message: The message; default the refusal token and its Remote Link text.
            reason: Why the panel refused.
        """
        self.reason = reason
        # The data layer may not import pydmp.wire at runtime, so the member is matched by name.
        self.requires_reauth = reason.name == "WRONG_KEY"
        super().__init__(message or f"login refused by panel (-{reason.value}): {reason.text}")

    def __reduce__(self) -> tuple[object, ...]:
        """Pickle with the keyword-only ``reason``.

        Returns:
            The reconstruction recipe.
        """
        return functools.partial(type(self), reason=self.reason), self.args


class DMPSessionExpiredError(DMPConnectionError):
    """The panel answered ``+V``: the session is not (or no longer) logged in.

    The cause is idle expiry (docs/protocol.md open item 2 **[bench]**) or a request sent before login
    on a listener that requires it (open item 1 **[bench]**).
    """


class DMPTimeoutError(DMPConnectionError):
    """Operation timed out."""


class DMPProtocolError(DMPError):
    """Protocol-level errors."""


class DMPInvalidResponseError(DMPProtocolError):
    """Invalid or unexpected response from panel."""


class DMPUnsupportedFirmwareError(DMPProtocolError):
    """No row layout pydmp knows covers the panel's firmware level for a page (older than every layout).

    Attributes:
        level: The panel's firmware level; the message names it and nothing else.
    """

    def __init__(self, level: int) -> None:
        """Create the error.

        Args:
            level: The panel's firmware level.
        """
        self.level = level
        super().__init__(f"unsupported panel firmware level {level}")

    def __reduce__(self) -> tuple[object, ...]:
        """Pickle with the level, not the message.

        Returns:
            The reconstruction recipe.
        """
        return type(self), (self.level,)


class DMPCommandError(DMPError):
    """The panel did not carry out a command.

    Attributes:
        command: Registry name of the command, e.g. ``"arm"``.
        reply: The decoded reply.
    """

    def __init__(self, command: str, reply: "Reply") -> None:
        """Create the error.

        Args:
            command: Registry name of the command.
            reply: The decoded reply.
        """
        self.command = command
        self.reply = reply
        super().__init__(self._message())

    def __reduce__(self) -> tuple[type[Self], tuple[str, "Reply"]]:
        """Rebuild from ``(command, reply)`` for pickle and copy (the message alone cannot rebuild it)."""
        return type(self), (self.command, self.reply)

    def _message(self) -> str:
        return f"{self.command} failed: {type(self.reply).__name__} reply"


class DMPCommandRejectedError(DMPCommandError):
    """The panel answered the generic reject ``--`` (unknown command, or a status gate refused it)."""

    def _message(self) -> str:
        return f"{self.command} rejected by panel (--)"


class DMPCommandNAKError(DMPCommandError):
    """The panel refused a command with a ``-`` status token.

    Attributes:
        code: The token.
        text: Its human-readable reason (Remote Link's text where the reference gives one).
    """

    def __init__(self, command: str, reply: "Nak") -> None:
        """Create the error.

        Args:
            command: Registry name of the command.
            reply: The refusal.
        """
        self.code: NakCode = reply.code
        self.text: str = reply.code.text_for(command)
        super().__init__(command, reply)

    def _message(self) -> str:
        return f"{self.command} refused by panel (-{self.code}): {self.text}"


class DMPInvalidParameterError(DMPError, ValueError):
    """Invalid parameter provided; also a ``ValueError``."""


class DMPHazardousDisabledError(DMPError):
    """A hazardous command was refused before anything was sent: the panel was built without ``allow_hazardous``.

    Attributes:
        command: Registry name of the refused command; the message names it and nothing else (never an
            argument or a body).
    """

    def __init__(self, command: str) -> None:
        """Create the error.

        Args:
            command: Registry name of the refused command.
        """
        self.command = command
        super().__init__(f"{command} is hazardous; construct the panel with allow_hazardous=True")

    def __reduce__(self) -> tuple[object, ...]:
        """Pickle with the command name, not the message.

        Returns:
            The reconstruction recipe.
        """
        return type(self), (self.command,)


class DMPDiscoveryError(DMPError):
    """An SDDP discovery socket could not be opened, bound, joined to the group or sent on."""


class DMPAreaError(DMPCommandNAKError):
    """The panel refused an area command (arm or disarm)."""


class DMPArmRefusedError(DMPAreaError):
    """The panel refused to arm because of faulted zones (``-CS``: nothing was armed; ``-CL``: unconfirmed).

    Attributes:
        faulted_zones: The zones the panel listed (up to 5).
    """

    def __init__(self, command: str, reply: "Nak") -> None:
        """Create the error.

        Args:
            command: Registry name of the command.
            reply: The refusal with its faulted zones.
        """
        self.faulted_zones: tuple[FaultedZone, ...] = reply.faulted
        super().__init__(command, reply)

    def _message(self) -> str:
        zones = ", ".join(str(zone.zone) for zone in self.faulted_zones)
        return super()._message() + (f" Faulted zones: {zones}." if zones else "")


class DMPZoneError(DMPCommandNAKError):
    """The panel refused a zone command (bypass or restore)."""


class DMPOutputError(DMPCommandNAKError):
    """The panel refused an output command."""
