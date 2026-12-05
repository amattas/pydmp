"""Area and zone states: ``StrEnum`` members whose values are the panel's wire letters.

A ``StrEnum`` member is a ``str``, so ``state == "A"`` comparisons and letter-keyed dicts keep working.
"""

from enum import StrEnum, unique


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
