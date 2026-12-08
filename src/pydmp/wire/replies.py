"""The closed reply model: every reply frame decodes to exactly one :data:`Reply` (docs/protocol.md "Framing").

:func:`decode_reply` never returns ``None``; a body it cannot classify raises
:class:`~pydmp.exceptions.DMPInvalidResponseError` whose message names the kind and the length only,
never the payload. Adding a reply kind is one dispatch row plus one constructor.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, final

from ..exceptions import DMPInvalidResponseError
from ..model.results import FaultedZone
from .codes import ARM_REFUSALS, AckCode, AuthFailure, NakCode
from .framing import strip_account

__all__ = [
    "Ack",
    "Data",
    "KeepAlive",
    "LoginAccepted",
    "LoginRefused",
    "Nak",
    "Rejected",
    "Reply",
    "SessionClosed",
    "decode_reply",
]

_LOGGER = logging.getLogger(__name__)

DATA_ROOTS: Final = (
    "WB",
    "WA",
    "WQ",
    "WS",
    "WX",
    "ZX1",
    "P=",
    "U",
    "ZL",
    "Zl",
    "Za",
    "Zi",
    "ZF",
    "ZG",
    "ZK",
    "ZH1",
    "ZH2",
    "ZQ",
    " ",
)
"""Roots of the ``*`` data replies pydmp decodes (the version reply's root is a space)."""
_INLINE_DATA: Final = ("EM", "EI")
"""The ``?EM`` and ``?EI`` replies, built inline as ``+`` tokens with a data payload ("Status tokens"); decoded as
``Data("EM")``/``Data("EI")``, never as the ``+E`` ack."""

_FAULT_CHUNK: Final = 19  # zzz + 16-character name ("Arm !C": -CS + rows)
_ZONE_DIGITS: Final = 3
_MAX_FAULTED: Final = 5
_ACCOUNT_DIGITS: Final = 5
_LOGIN_FORMAT: Final = "2"
_LOGIN_FLAGS: Final = frozenset("01")


@final
@dataclass(frozen=True, slots=True)
class Ack:
    """A ``+`` status token answering a command.

    Attributes:
        code: The token.
    """

    code: AckCode


@final
@dataclass(frozen=True, slots=True)
class Nak:
    """A ``-`` status token refusing a command.

    Attributes:
        code: The token.
        faulted: The faulted zones an arm refusal (``-CS``/``-CL``) lists; empty otherwise.
    """

    code: NakCode
    faulted: tuple[FaultedZone, ...] = ()


@final
@dataclass(frozen=True, slots=True)
class Data:
    """A ``*`` data reply.

    Attributes:
        root: The reply root from :data:`DATA_ROOTS`, e.g. ``"WB"``, or ``"EM"``/``"EI"`` for the inline ``+EM``
            window header and ``+EI`` history page.
        payload: Everything after the root, tail included; never shown in ``repr``.
    """

    root: str
    payload: str = field(repr=False)


@final
@dataclass(frozen=True, slots=True)
class KeepAlive:
    """The ``*H`` keep-alive reply."""


@final
@dataclass(frozen=True, slots=True)
class Rejected:
    """The ``--`` generic reject (unknown command, or a status gate refused it)."""


@final
@dataclass(frozen=True, slots=True)
class SessionClosed:
    """A bare ``+V``: the logout reply, or the session is not (or no longer) logged in."""


@final
@dataclass(frozen=True, slots=True)
class LoginAccepted:
    """The ``+V0…``/``+V1…`` login banner.

    Attributes:
        flag: The flag digit after ``+V`` (0 or 1).
        account: The panel account, 5 zero-padded digits.
        area_accounts: One 5-digit account number per area.
    """

    flag: int
    account: str
    area_accounts: tuple[str, ...]


@final
@dataclass(frozen=True, slots=True)
class LoginRefused:
    """A login refusal (``-VC``, ``-VA``, ``-VB``, ``-VU``).

    Attributes:
        reason: Why the panel refused.
    """

    reason: AuthFailure


type Reply = Ack | Nak | Data | KeepAlive | Rejected | SessionClosed | LoginAccepted | LoginRefused
"""Every reply kind pydmp decodes."""


def _invalid(kind: str, body: str) -> DMPInvalidResponseError:
    return DMPInvalidResponseError(f"undecodable {kind} reply ({len(body)} bytes)")


def _digits(text: str) -> bool:
    return text.isascii() and text.isdigit()


def _faulted(rows: str) -> tuple[FaultedZone, ...]:
    whole = len(rows) - len(rows) % _FAULT_CHUNK
    if whole < len(rows):
        _LOGGER.debug("arm refusal: ignoring a %d-byte partial faulted-zone row", len(rows) - whole)
    chunks = [rows[i : i + _FAULT_CHUNK] for i in range(0, whole, _FAULT_CHUNK)]
    if len(chunks) > _MAX_FAULTED or not all(_digits(chunk[:_ZONE_DIGITS]) for chunk in chunks):
        raise _invalid("arm refusal", rows)
    return tuple(FaultedZone(zone=int(chunk[:_ZONE_DIGITS]), name=chunk[_ZONE_DIGITS:].rstrip()) for chunk in chunks)


def _status(body: str) -> Reply:
    token = body[1:]
    if body == "+V":
        return SessionClosed()
    if body[:2] == "+V" and body[2:3] in _LOGIN_FLAGS:
        return _login(body)
    if token[:2] in _INLINE_DATA:
        return Data(token[:2], token[2:])
    if token in AckCode:
        return Ack(AckCode(token))
    raise _invalid("status", body)


def _login(body: str) -> LoginAccepted:
    flag, fmt, rest = body[2], body[3:4], body[4:]
    if fmt != _LOGIN_FORMAT or not _digits(rest) or len(rest) % _ACCOUNT_DIGITS or not rest:
        raise _invalid("login", body)
    accounts = tuple(rest[i : i + _ACCOUNT_DIGITS] for i in range(0, len(rest), _ACCOUNT_DIGITS))
    return LoginAccepted(flag=int(flag), account=accounts[0], area_accounts=accounts[1:])


def _refusal(body: str) -> Reply:
    token = body[1:]
    if body == "--":
        return Rejected()
    if token[:2] in ARM_REFUSALS:
        return Nak(NakCode(token[:2]), _faulted(token[2:]))
    if token in AuthFailure:
        return LoginRefused(AuthFailure(token))
    if token in NakCode:
        return Nak(NakCode(token))
    raise _invalid("refusal", body)


def _data(body: str) -> Reply:
    if body == "*H":
        return KeepAlive()
    roots = [root for root in DATA_ROOTS if body.startswith(root, 1)]
    if not roots:
        raise _invalid("data", body)
    root = max(roots, key=len)
    return Data(root, body[1 + len(root) :])


_DISPATCH: Final[Mapping[str, Callable[[str], Reply]]] = MappingProxyType({"+": _status, "-": _refusal, "*": _data})


def decode_reply(frame: bytes) -> Reply:
    """Decode one reply frame.

    Args:
        frame: One :class:`~pydmp.wire.framing.FrameReader` frame, ``@ SP AAAAA <body>``.

    Returns:
        The reply.

    Raises:
        DMPInvalidResponseError: If the header is malformed or the body is empty, unknown or not
            modelled; the message never carries the body.
    """
    _, body = strip_account(frame)
    constructor = _DISPATCH.get(body[:1])
    if constructor is None:
        raise _invalid("empty" if not body else "unknown", body)
    return constructor(body)
