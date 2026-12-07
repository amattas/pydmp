"""Area, zone and output states: ``StrEnum`` members whose values are the panel's wire letters.

A ``StrEnum`` member is a ``str``, so ``state == "A"`` comparisons and letter-keyed dicts keep working.
"""

from enum import StrEnum, unique
from typing import Final

from ..exceptions import DMPInvalidParameterError


@unique
class AreaState(StrEnum):
    """Armed state of an area (docs/protocol.md "Areas ``?WA<aa>``", "Zones ``?WB``").

    The panel reports armed or disarmed only: ``?WA`` status ``Y`` and ``B`` read as :attr:`ARMED`, ``N`` as
    :attr:`DISARMED`; a ``?WB`` area header carries ``A`` or ``D``. Home, Sleep and Away are application
    names for sets of armed areas, never panel states.
    """

    ARMED = "A"
    DISARMED = "D"


@unique
class ZoneState(StrEnum):
    """Status letter of a ``?WB`` zone record (docs/protocol.md "Zones ``?WB``").

    Precedence, as the panel writes the letter: :attr:`BYPASSED` (``X``) wins over everything; otherwise
    the letter follows the electrical state, ``N`` normal (``L`` when its battery is low), ``S`` short,
    ``O`` open (``M`` when the device is missing). A fourth electrical state writes nothing, so the
    reply-buffer filler ``-`` remains: :attr:`UNUSED`.
    """

    NORMAL = "N"
    OPEN = "O"
    SHORT = "S"
    BYPASSED = "X"
    LOW_BATTERY = "L"
    MISSING = "M"
    UNUSED = "-"


@unique
class OutputState(StrEnum):
    """Output letter of a ``?WQ`` row, and mode of a ``!Q`` command.

    docs/protocol.md "Outputs ``?WQ<sss>``" lists the read-back letters, "Outputs ``!Q``" the modes.
    :attr:`MOMENTARY` is a command mode only: the panel reads a momentary output back as :attr:`OFF`.
    :attr:`WINK`, :attr:`PANIC_ALARM` and :attr:`PANIC_TEST` are read only, never sent.
    """

    OFF = "O"
    STEADY = "S"
    PULSE = "P"
    TEMPORAL = "T"
    WINK = "W"
    PANIC_ALARM = "a"
    PANIC_TEST = "t"
    MOMENTARY = "M"


@unique
class SystemItemState(StrEnum):
    """State of one ``?WS`` system item (docs/protocol.md "System status ``?WS``").

    The panel writes ``N`` or ``R`` for normal (both read as :attr:`NORMAL`) and ``T`` for trouble; an item
    the panel does not use reads ``-`` and is reported as ``None``, not as a member.
    """

    NORMAL = "N"
    TROUBLE = "T"


OUTPUT_COMMAND_MODES: Final[frozenset[OutputState]] = frozenset(
    {OutputState.OFF, OutputState.STEADY, OutputState.PULSE, OutputState.MOMENTARY, OutputState.TEMPORAL}
)
"""The ``!Q`` modes ("Outputs ``!Q``": ``O S P M T``); the panel accepts any letter, so only these are sent."""
OUTPUT_ACTIVE_STATES: Final[frozenset[OutputState]] = frozenset(
    {OutputState.STEADY, OutputState.PULSE, OutputState.TEMPORAL, OutputState.WINK}
)
"""Read-back letters of an output that is on (``Output.is_on``; ``toggle()`` turns these off)."""


def parse_state[S: StrEnum](kind: type[S], value: S | str) -> S:
    """Return ``value`` as a member of the state enum ``kind`` (a member, or its wire letter).

    Args:
        kind: :class:`AreaState`, :class:`ZoneState` or :class:`OutputState`.
        value: A member or a wire letter, e.g. ``"X"``.

    Returns:
        The member.

    Raises:
        DMPInvalidParameterError: If ``value`` is not one of ``kind``'s letters.
    """
    try:
        return kind(value)
    except ValueError:
        raise DMPInvalidParameterError(f"{kind.__name__}: not a panel state letter") from None


def read_back(mode: OutputState) -> OutputState:
    """The ``?WQ`` letter an output reads back after the panel accepted ``!Q`` ``mode``.

    "Outputs ``?WQ<sss>``": ``O`` is also read back after momentary; every other mode reads back as itself.

    Args:
        mode: A ``!Q`` mode, a member or its 1.x letter (``"M"``).

    Returns:
        ``OFF`` for ``MOMENTARY``, else ``mode``, always as a member.
    """
    return OutputState.OFF if mode == OutputState.MOMENTARY else OutputState(mode)
