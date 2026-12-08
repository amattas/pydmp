r"""Serial 3 messages and typed events (docs/protocol.md "Realtime events (Serial 3 / PC Log)").

:class:`S3Message` is one event body split on ``\``; :class:`ParsedEvent` is what ``parse_s3_message``
reads from it. Both are frozen and slotted: derive a changed copy with ``dataclasses.replace()``.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import final

from ..const.events import DMPEventType
from ..model.history import HistoryWindow
from ..model.types import Unsubscribe

__all__ = [
    "EventCallback",
    "EventHistory",
    "MessageCallback",
    "ParsedEvent",
    "S3Message",
    "Unsubscribe",
    "account_matches",
]


@final
@dataclass(frozen=True, slots=True)
class S3Message:
    r"""One Serial 3 event body, split on ``\``.

    Attributes:
        account: The frame's account field, surrounding spaces removed (``"1"`` or ``"00001"``).
        definition: The event definition, the body's first two characters (``"Za"``, ``"Zq"``).
        type_code: The first ``t`` sub-message without its quote (``"BU"``; for ``Zs`` the system-message
            number, ``"070"``), or ``None``.
        fields: The body split on ``\``: the definition, ``LLL``, each sub-message, and a final ``""``.
        raw: The body as received.
        minutes_ago: Minutes since the event occurred, from the frame header (``&<min5>`` or ``/<min5>``).
    """

    account: str
    definition: str
    type_code: str | None
    fields: list[str]
    raw: str
    minutes_ago: int = 0


@final
@dataclass(frozen=True, slots=True)
class ParsedEvent:
    r"""A Serial 3 event with typed codes; fields that do not apply to its category are ``None``.

    The ``str`` fields keep the panel's text (``area`` ``"001"``); the typed siblings are ``int`` only when that
    text is all digits. Names have their 16-character padding removed and are otherwise kept as
    received: the panel sends a ``\`` in a name as ``/`` and a ``"`` as ``'``, which cannot be told apart from a
    real ``/`` or ``'``.

    Attributes:
        account: As :attr:`S3Message.account`.
        category: The event definition, or ``None`` for one this library does not know.
        type_code: As :attr:`S3Message.type_code`.
        code_enum: The type code as the category's enum (``DMPZoneEvent.BURGLARY``), or ``None``.
        area: Area number text (``a`` sub-message).
        area_name: Area name.
        zone: Zone number text (``z`` sub-message).
        zone_name: Zone name.
        device: Device or output number text (``v`` sub-message).
        device_name: Device or output name.
        system_code: ``Zs`` only: the system-message number from the type field (``"070"``).
        system_text: ``Zs`` only: that message's text, when known.
        fields: As :attr:`S3Message.fields`.
        raw: As :attr:`S3Message.raw`.
        area_number: ``area`` as an ``int``.
        zone_number: ``zone`` as an ``int``.
        user: User number (``u`` sub-message) as an ``int``.
        user_name: User name.
        qualifiers: The text of each ``e`` sub-message after the ``e``, separator and quote removed (``"AC"``);
            the layout after the ``e`` is not given by the reference **[bench]**.
        minutes_ago: Minutes since the event occurred.
        is_replay: ``minutes_ago > 0``: the panel re-sent an older event (it retries for up to 45 days).
    """

    account: str
    category: DMPEventType | None
    type_code: str | None
    code_enum: StrEnum | None
    area: str | None
    area_name: str | None
    zone: str | None
    zone_name: str | None
    device: str | None
    device_name: str | None
    system_code: str | None
    system_text: str | None
    fields: list[str]
    raw: str
    area_number: int | None = None
    zone_number: int | None = None
    user: int | None = None
    user_name: str | None = None
    qualifiers: tuple[str, ...] = ()
    minutes_ago: int = 0
    is_replay: bool = False


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class EventHistory:
    """The events of one event-history window (docs/protocol.md "Get time / event history ``?EM`` ``?EI``").

    History is never live state: every event is ``is_replay=True`` whatever its age, and none may be passed to
    ``apply_event``.

    Attributes:
        window: The window that was read.
        count: The record count the panel reported for the window.
        events: The events read, in panel order; fewer than ``count`` when rows were unreadable or the panel
            ended the walk early.
    """

    window: HistoryWindow
    count: int
    events: tuple[ParsedEvent, ...]


type EventCallback = Callable[[ParsedEvent], Awaitable[None] | None]
"""A ``subscribe`` callback: sync or async, called with each dispatched event."""
type MessageCallback = Callable[[S3Message], Awaitable[None] | None]
"""A deprecated ``register_callback`` callback, called with each dispatched message."""


def _account_number(account: str) -> int | None:
    digits = account.strip()
    return int(digits) if digits.isascii() and digits.isdecimal() else None


def account_matches(event_account: str, panel_account: str) -> bool:
    """Whether an event came from the panel with ``panel_account`` (the foreign-account rule).

    Accounts compare as numbers after surrounding spaces are removed, so ``"    1"``, ``"1"`` and ``"00001"``
    match ("Framing": a space reads as ``0``; the listener accepts only right-justified account fields, so the
    spaces it passes on are leading). An account that is not all digits matches nothing. Serial 3
    frames are not authenticated and one listener may serve several panels, so a direct subscriber that
    updates one panel's state must check this first.

    Args:
        event_account: ``ParsedEvent.account`` (or ``S3Message.account``).
        panel_account: The panel's account, 1-5 digits.

    Returns:
        Whether both are digit strings naming the same account.
    """
    event, panel = _account_number(event_account), _account_number(panel_account)
    return event is not None and event == panel
