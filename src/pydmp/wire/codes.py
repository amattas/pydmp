"""Status tokens of a reply body (docs/protocol.md "Status tokens").

Every token the reference lists is exactly one of: an :class:`AckCode` (``+`` success), a
:class:`NakCode` (``-`` refusal), an :class:`AuthFailure` (``-`` login refusal), a decoder special case
(:data:`SPECIAL_TOKENS`) or a token pydmp does not decode (:data:`NOT_MODELLED`, with the reason).
Enum values are the token without its leading ``+``/``-``.
"""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final

__all__ = ["AckCode", "AuthFailure", "NakCode"]


class AckCode(StrEnum):
    """``+`` tokens answering an allow-listed command."""

    C = "C"
    """Armed (also when already armed)."""
    CB = "CB"
    """Armed with zones bypassed."""
    CF = "CF"
    """Armed with zones forced."""
    O = "O"  # noqa: E741 - the wire token
    """Disarmed."""
    X = "X"
    """Zone bypassed."""
    Y = "Y"
    """Zone reset."""
    Q = "Q"
    """Output command accepted."""
    E = "E"
    """Sensor reset sent."""
    J = "J"
    """Door access sent."""
    M = "M"
    """Keypad message sent."""
    D = "D"
    """Time set."""
    P = "P"
    """User code write accepted."""
    U = "U"
    """Profile write accepted."""


class NakCode(StrEnum):
    """``-`` tokens refusing a command (login refusals are :class:`AuthFailure`).

    ``text`` is Remote Link's error text where the reference gives one, a shared text for the
    rights failures (which cannot occur on a ``!V2`` session) and a generic text otherwise.
    """

    CA = "CA"
    CS = "CS"
    CL = "CL"
    OA = "OA"
    OO = "OO"
    XU = "XU"
    XP = "XP"
    YU = "YU"
    Q = "Q"
    JA = "JA"
    MB = "MB"
    MC = "MC"
    D = "D"
    E = "E"
    B = "B"
    RU = "RU"
    RC = "RC"
    RH = "RH"
    NV = "NV"
    SF = "SF"
    VD = "VD"
    VN = "VN"
    VR = "VR"
    E_A = "Ea"
    E_B = "Eb"
    E_I = "Ei"
    E_Z = "Ez"
    C_V = "C-V"
    OV = "OV"
    OP = "OP"
    PV = "PV"
    UV = "UV"
    JV = "JV"
    QV = "QV"
    PA = "PA"
    EV = "EV"
    VV = "VV"

    @property
    def text(self) -> str:
        """The human-readable reason for this refusal."""
        return _NAK_TEXT.get(self, _RIGHTS_TEXT if self in _RIGHTS_FAILURES else _GENERIC_TEXT)

    def text_for(self, command: str) -> str:
        """The reason for this refusal of ``command``, where Remote Link words it per command.

        Args:
            command: Registry name of the refused command.

        Returns:
            The per-command text (``-Q`` to ``silence_alarm``: "Unable to silence alarm."), else :attr:`text`.
        """
        return _NAK_TEXT_BY_COMMAND.get((command, self), self.text)


class AuthFailure(StrEnum):
    """Login (``!V2``) refusals."""

    WRONG_KEY = "VC"
    """Invalid remote key (the session is reset)."""
    NOT_ALLOWED = "VA"
    """The listener does not allow login (the session is reset)."""
    BUSY = "VB"
    """Busy, or a session is already logged in (double login **[bench]**, docs/protocol.md open item 2)."""
    ACCOUNT_MISMATCH = "VU"
    """Wrong account information."""

    @property
    def text(self) -> str:
        """Remote Link's text for this refusal (docs/protocol.md "Status tokens")."""
        return _AUTH_TEXT[self]


ARM_REFUSALS: Final = frozenset({NakCode.CS, NakCode.CL})
"""Arm refusals that list faulted zones: ``-CS`` + rows ("Arm !C"); ``-CL`` is listed with a bad-zone list
only in Remote Link's error texts ("Status tokens"), and its row layout is assumed to match ``-CS``
(unconfirmed)."""

_GENERIC_TEXT: Final = "Refused by panel."
_RIGHTS_TEXT: Final = "Not permitted for this session."
_RIGHTS_FAILURES: Final = frozenset(
    {
        NakCode.C_V,
        NakCode.OV,
        NakCode.OP,
        NakCode.PV,
        NakCode.UV,
        NakCode.JV,
        NakCode.QV,
        NakCode.PA,
        NakCode.EV,
        NakCode.VV,
    }
)
"""The rights failures docs/protocol.md "Session" lists, plus ``-EV`` (meaning not established) and ``-VV``
(checksum-mode re-auth failure, "Not for general use"); none can occur on a ``!V2`` session pydmp opens."""
_NAK_TEXT: Final[Mapping[NakCode, str]] = MappingProxyType(
    {
        NakCode.CA: "Unable to arm. Invalid area selection.",
        NakCode.CS: "Unable to arm.",
        NakCode.CL: "Unable to arm.",
        NakCode.OA: "Unable to disarm.",
        NakCode.OO: "Command disabled in panel.",
        NakCode.XU: "Unused zone.",
        NakCode.YU: "Unused zone.",
        NakCode.XP: "Unable to bypass priority zone.",
        NakCode.Q: "Unable to send output command.",
        NakCode.JA: "Unable to send door access.",
        NakCode.MC: "Printer not enabled.",
        NakCode.MB: "No room in panel for message.",
    }
)
_NAK_TEXT_BY_COMMAND: Final[Mapping[tuple[str, NakCode], str]] = MappingProxyType(
    {("silence_alarm", NakCode.Q): "Unable to silence alarm."}
)
"""docs/protocol.md "Status tokens": ``-Q`` reads "Unable to silence alarm." when it refuses ``!Q000O``."""

_AUTH_TEXT: Final[Mapping[AuthFailure, str]] = MappingProxyType(
    {
        AuthFailure.WRONG_KEY: "Invalid remote key.",
        AuthFailure.ACCOUNT_MISMATCH: "Wrong account information.",
        AuthFailure.BUSY: "Panel busy with other communication.",
        AuthFailure.NOT_ALLOWED: "Receiver not authorized to connect.",
    }
)

SPECIAL_TOKENS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "--": "Rejected: generic reject",
        "*H": "KeepAlive: keep-alive reply",
        "+V": "SessionClosed: logout reply, or the session is not logged in",
        "+V0": "LoginAccepted: the +V0…/+V1… login banner",
        "+EM": "Data: the ?EM get-time header, root EM (not Ack +E)",
    }
)
"""Tokens ``pydmp.wire.replies.decode_reply`` decodes to a reply kind of their own."""

_OUTSIDE: Final = "answers a command outside the allow-list"
NOT_MODELLED: Final[Mapping[str, str]] = MappingProxyType(
    {
        "+H": "never emitted on the integrator listeners in v213",
        "+I": _OUTSIDE,
        "+N": _OUTSIDE,
        "+K": _OUTSIDE,
        "+S-": _OUTSIDE,
        "+T0": "answers !T0 (checksum mode), which is never sent",
        "+RU": "answers !RU, which is on the Do not send list",
        "+VC": "meaning not established; not sent by any allow-listed command",
        "+BC": "answers !BC (alarm cancel), not on the allow-list",
        "+BV": "answers !BV (alarm verify), not on the allow-list",
        "+Ec": "answers an !E selector outside the allow-list",
        "+Ed": "answers an !E selector outside the allow-list",
        "+E213": "built inline by the firmware; meaning not established",
        "+EI": "?EI (event history) is not decoded yet",
    }
)
"""Tokens pydmp does not decode, with the reason; a reply carrying one raises ``DMPInvalidResponseError``."""
